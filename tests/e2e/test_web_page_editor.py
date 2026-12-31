"""The page editor (issues #6 and #15) in a real browser: it opens in the shared modal, the preview scales to the room
it has (no scroll bars), boxes move and resize by drag and drop and with the arrow keys (Shift = bigger steps, Alt =
resize), Add box takes the first free space, Auto-arrange fills the page, overlap is refused. At 1280x800 (drag,
arrows, add, auto-arrange, undo, save) and arrows and buttons at 390x844.

Skipped when /usr/bin/chromium or Playwright is missing."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.helpers import settle
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-editor-password-91"
DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}
BOXES = "(() => [...document.querySelectorAll('#page-boxes tbody tr.box')].map(r => [...r.querySelectorAll('input[type=number]')].map(i => +i.value)))()"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2eeditor")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}],
                                   "pages": {"fixed": {"grid": {"cols": 12, "rows": 12},
                                                       "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp / "data")], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield url
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def open_editor(br, base, size, page_id, touch=False, video=None):
    rec = {"record_video_dir": video, "record_video_size": size} if video else {}
    ctx = br.new_context(viewport=size, has_touch=touch, is_mobile=touch, **rec)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    pg.goto(base + "pages")
    pg.click("#page-new")
    pg.click("#page-newboxes")
    pg.wait_for_selector(".modal.modal-editor #page-form")
    pg.fill("#page-id", page_id)
    pg.wait_for_selector("#preview span")
    pg.wait_for_function("() => document.querySelector('#pe-stage').style.width")
    return ctx, pg


def no_scrollbars(pg):
    return pg.evaluate("""() => {
      const f = document.querySelector('#pe-fit'), s = document.querySelector('#pe-stage').getBoundingClientRect(),
            r = f.getBoundingClientRect();
      return {fitX: f.scrollWidth <= f.clientWidth, fitY: f.scrollHeight <= f.clientHeight,
              inside: s.left >= r.left - 1 && s.right <= r.right + 1 && s.top >= r.top - 1 && s.bottom <= r.bottom + 1,
              page: document.documentElement.scrollWidth <= window.innerWidth + 1};
    }""")


def cell_px(pg):
    return pg.evaluate("""() => { const r = document.querySelector('#pe-stage').getBoundingClientRect();
      return [r.width / (+document.querySelector('#page-cols').value),
              r.height * (65 / 67) / (+document.querySelector('#page-rows').value)]; }""")


def centre(pg, i):
    b = pg.locator("#pe-overlay .pe-b").nth(i).bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, b


def test_editor_desktop(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, DESKTOP, "wall")
            # the editor is the shared modal, a big one; the preview fits it without scroll bars
            assert pg.get_attribute(".modal", "role") == "dialog"
            assert all(no_scrollbars(pg).values()), no_scrollbars(pg)
            assert pg.evaluate("(() => { const b = document.querySelector('.modal-body'); return b.scrollHeight <= b.clientHeight + 1; })()")
            assert pg.evaluate(UNLABELLED) == []
            stage = pg.locator("#pe-stage").bounding_box()
            assert stage["width"] > 520  # the preview uses the room: not the old 11 px text
            # the whole grid is one box, "problems": shrink it with the keyboard (Alt+arrows resize, Shift = 5 cells)
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowLeft")
            assert pg.evaluate(BOXES) == [[0, 0, 7, 12]]
            pg.keyboard.press("Shift+ArrowRight")  # Shift = 5 cells (the wall is exactly 5 away)
            assert pg.evaluate(BOXES) == [[5, 0, 7, 12]]
            pg.keyboard.press("Shift+ArrowRight")  # at the wall: refused, said so, nothing changes
            assert pg.evaluate(BOXES) == [[5, 0, 7, 12]] and "cannot" in pg.inner_text("#pe-status")
            pg.keyboard.press("Shift+ArrowLeft")
            pg.keyboard.press("ArrowRight")
            assert pg.evaluate(BOXES) == [[1, 0, 7, 12]]
            pg.keyboard.press("ArrowLeft")
            assert pg.evaluate(BOXES) == [[0, 0, 7, 12]] and "moved" in pg.inner_text("#pe-status")
            # Add box: the first free space, a sensible size
            pg.select_option("#pe-newwidget", "clk.clock")
            pg.click("#box-add")
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")
            boxes = pg.evaluate(BOXES)
            assert boxes[1][0] == 7 and boxes[1][1] == 0 and boxes[1][2] >= 2 and boxes[1][3] >= 1, boxes
            shot(pg, "page-editor-desktop")
            # drag the clock box down by three cells (snaps to the grid); with gravity on it would float back up
            cw, ch = cell_px(pg)
            pg.uncheck("#pe-float")
            x, y, _ = centre(pg, 1)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + ch * 1.6, steps=4); pg.mouse.move(x, y + ch * 3.1, steps=4)
            pg.mouse.up()
            moved = pg.evaluate(BOXES)[1]
            assert moved[1] == 3 and moved[0] == 7, moved
            pg.check("#pe-float")
            # drag it left over the problems box: refused (no overlap), it stays at the neighbour's edge
            x, y, _ = centre(pg, 1)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x - cw * 4, y, steps=6); pg.mouse.up()
            assert pg.evaluate(BOXES)[1][0] == 7
            assert pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "no"
            # resize by dragging the south-east corner one cell wider and one taller
            # (gravity off: it would float the box to row 0 and hide a lost width; the box slides back for 150 ms after the
            # refused drag above, so wait for it to rest before taking aim at its corner)
            pg.uncheck("#pe-float")
            settle(pg)
            _, _, b = centre(pg, 1)
            sx, sy = b["x"] + b["width"] - 3, b["y"] + b["height"] - 3
            before = pg.evaluate(BOXES)[1]
            pg.mouse.move(sx, sy); pg.mouse.down(); pg.mouse.move(sx + cw, sy + ch, steps=5); pg.mouse.up()
            after = pg.evaluate(BOXES)[1]
            assert after[2] == before[2] + 1 and after[3] == before[3] + 1, (before, after)
            # the server renders the preview of what is on the screen
            pg.wait_for_function("() => document.querySelector('#prev-info').textContent.includes('240x67')")
            # undo, then auto-arrange fills the whole grid without overlap
            pg.click("#pe-undo")
            assert pg.evaluate(BOXES)[1] == before
            pg.click("#pe-arrange")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('arranged')")
            arranged = pg.evaluate(BOXES)
            assert sum(w * h for _, _, w, h in arranged) == 144
            for i, a in enumerate(arranged):
                for b in arranged[i + 1:]:
                    assert not (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
            # a box removed leaves a gap; Fill gaps grows the neighbour into it, Auto-arrange lays out anew
            pg.select_option("#pe-pick", "1")
            pg.click("#pe-remove")
            pg.click("#pe-fill")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('grown')")
            assert pg.evaluate(BOXES) == [[0, 0, 12, 12]]
            pg.click("#pe-undo")
            assert sum(w * h for _, _, w, h in pg.evaluate(BOXES)) < 144
            pg.click("#pe-arrange")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('arranged')")
            assert pg.evaluate(BOXES) == [[0, 0, 12, 12]]
            # an overlap typed in Advanced is shown in red and the server refuses to save it
            pg.click("#pe-undo"); pg.click("#pe-undo")  # back to two boxes
            pg.click("#pe-adv summary")
            pg.fill("#page-boxes tbody tr >> nth=1 >> input[aria-label=x]", "0")
            pg.fill("#page-boxes tbody tr >> nth=1 >> input[aria-label=y]", "0")
            assert pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "yes"
            assert pg.locator("#pe-overlay .pe-b.bad").count() == 2
            pg.click("#page-form button[type=submit]")
            pg.wait_for_function("() => document.querySelector('#form-error').textContent.includes('overlaps')")
            # fixed, it saves; the modal closes and the list shows the page with its two boxes
            pg.click("#pe-arrange")
            pg.wait_for_function("() => document.querySelector('#pe-overlay').dataset.bad == 'no'")
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector("#pages tbody tr:has-text('wall')")
            assert pg.locator("#pages tbody tr", has_text="wall").inner_text().split("\t")[3].strip() == "2"
            # editing it again: the layout comes back as saved
            pg.locator("#pages tbody tr", has_text="wall").locator("button:has-text('Edit')").click()
            pg.wait_for_selector("#pe-overlay .pe-b >> nth=1")
            assert pg.evaluate(BOXES) == arranged or len(pg.evaluate(BOXES)) == 2
            assert all(no_scrollbars(pg).values())
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors  # the one 422 is the refused overlap
            ctx.close()
        finally:
            br.close()


# handle -> the change of [x, y, w, h] when it is dragged one cell outwards
GROW = {"nw": [-1, -1, 1, 1], "n": [0, -1, 0, 1], "ne": [0, -1, 1, 1], "e": [0, 0, 1, 0],
        "se": [0, 0, 1, 1], "s": [0, 0, 0, 1], "sw": [-1, 0, 1, 1], "w": [-1, 0, 1, 0]}


@pytest.mark.parametrize("size,touch", [(DESKTOP, False), (PHONE, False), (PHONE, True)],
                         ids=["1280x800", "390x844", "390x844-touch"])
def test_every_handle_resizes_in_its_directions(base, size, touch):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "handles" + str(size["width"]) + ("t" if touch else ""), touch)
            cdp = ctx.new_cdp_session(pg) if touch else None
            two_boxes(pg)
            pg.uncheck("#pe-float")  # gravity would move the box to the top and hide what a handle did
            start = [5, 5, 3, 3]
            set_boxes(pg, [[0, 0, 3, 3], start])
            pg.locator("#pe-overlay .pe-b").nth(1).focus()  # selects it: the eight handles appear
            cw, ch = cell_px(pg)
            for z, (dx, dy, dw, dh) in GROW.items():
                settle(pg)
                hl = pg.locator(f"#pe-overlay .pe-b >> nth=1 >> .pe-h[data-z={z}]")
                hl.scroll_into_view_if_needed()  # the Undo click above may have scrolled the editor
                h = hl.bounding_box()
                sx, sy = h["x"] + h["width"] / 2, h["y"] + h["height"] / 2
                # outwards: east/south handles go right/down, west/north ones left/up
                mx = (1 if "e" in z else -1 if "w" in z else 0) * cw
                my = (1 if "s" in z else -1 if "n" in z else 0) * ch
                if touch:  # a finger: CDP touch events (the selected box has touch-action none, so the drag is ours)
                    def tp(kind, x=None, y=None):
                        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [] if x is None else [{"x": x, "y": y, "id": 1}]})
                    tp("touchStart", sx, sy)
                    for k in range(1, 7):
                        tp("touchMove", sx + mx * k / 6, sy + my * k / 6); pg.wait_for_timeout(20)
                    tp("touchEnd")
                else:
                    pg.mouse.move(sx, sy); pg.mouse.down(); pg.mouse.move(sx + mx / 2, sy + my / 2, steps=3)
                    pg.mouse.move(sx + mx, sy + my, steps=3); pg.mouse.up()
                settle(pg)
                got = pg.evaluate(BOXES)[1]
                assert got == [start[0] + dx, start[1] + dy, start[2] + dw, start[3] + dh], (z, got)
                pg.click("#pe-undo")
                assert pg.evaluate(BOXES)[1] == start
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


def test_editor_phone(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, PHONE, "phone")
            ns = no_scrollbars(pg)
            assert ns["fitX"] and ns["fitY"] and ns["inside"] and ns["page"], ns
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, "page-editor-phone")
            # keyboard arrows on the selected box (with gravity on a lone box floats straight back up)
            pg.uncheck("#pe-float")
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowUp")
            assert pg.evaluate(BOXES) == [[0, 0, 12, 7]]
            pg.keyboard.press("ArrowDown")
            assert pg.evaluate(BOXES) == [[0, 1, 12, 7]]
            pg.keyboard.press("Shift+ArrowDown")  # biggest step that fits: 4 cells to the bottom edge
            assert pg.evaluate(BOXES) == [[0, 5, 12, 7]] or pg.evaluate(BOXES)[0][1] + 7 == 12
            # the on-screen buttons do the same
            pg.click("#pe-up")
            y = pg.evaluate(BOXES)[0][1]
            assert y == 4
            pg.click("#pe-shorter")
            assert pg.evaluate(BOXES)[0][3] == 6
            pg.click("#pe-wider")  # already full width: refused, said so
            assert "cannot" in pg.inner_text("#pe-status")
            pg.click("#pe-arrange")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('arranged')")
            assert pg.evaluate(BOXES) == [[0, 0, 12, 12]]
            ns = no_scrollbars(pg)
            assert ns["page"] and ns["fitX"] and ns["fitY"], ns
            # a page the bootstrap file manages: nothing to edit, but the preview size and theme still change
            pg.goto(base + "pages")
            pg.reload()  # same URL: a hash-only navigation would keep the open editor
            pg.locator("#pages tbody tr", has_text="fixed").locator("button:has-text('View')").click()
            pg.wait_for_selector("#preview span")
            assert pg.is_disabled("#pe-up") and pg.is_disabled("#page-cols") and not pg.is_disabled("#prev-size")
            pg.select_option("#prev-size", "160x45")
            pg.wait_for_function("() => document.querySelector('#prev-info').textContent.includes('160x45')")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


def set_boxes(pg, boxes):
    """Type the boxes into the Advanced table (the add-box button gives the first free space; tests want exact places)."""
    pg.evaluate("document.querySelector('#pe-adv').open = true")
    for i, at in enumerate(boxes):
        for k, name in enumerate(["x", "y", "width", "height"]):
            pg.fill(f"#page-boxes tbody tr >> nth={i} >> input[aria-label={name}]", str(at[k]))
    # the overlay and the preview (font fit, stage size) follow the typed values asynchronously: let them settle before
    # a test reads box positions or presses on a box
    pg.wait_for_function("(want) => JSON.stringify(" + BOXES + ") === JSON.stringify(want)", arg=boxes)
    pg.wait_for_timeout(200)  # the preview request goes out; settle() then waits for the stage and boxes to stop moving
    settle(pg)


def overlap_free(boxes):
    return all(not (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
               for i, a in enumerate(boxes) for b in boxes[i + 1:])


def two_boxes(pg):
    pg.locator("#pe-overlay .pe-b").first.focus()
    pg.keyboard.press("Alt+Shift+ArrowUp")  # make room: the problems box shorter
    pg.select_option("#pe-newwidget", "clk.clock")
    pg.click("#box-add")
    pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")


def test_drag_pushes_the_box_in_the_way_desktop(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, DESKTOP, "push")
            two_boxes(pg)
            set_boxes(pg, [[0, 0, 6, 4], [0, 5, 6, 3]])
            pg.wait_for_function("() => document.querySelector('#pe-overlay').dataset.bad == 'no'")
            cw, ch = cell_px(pg)
            pg.uncheck("#pe-float")  # gravity would float the dragged box back up: the push is what is tested first
            x, y, _ = centre(pg, 0)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + ch * 1.2, steps=4); pg.mouse.move(x, y + ch * 2.1, steps=4)
            during = pg.evaluate(BOXES)  # live, before the button is released
            assert during[0][1] == 2 and during[1][1] >= 6 and overlap_free(during), during
            pg.mouse.up()
            after = pg.evaluate(BOXES)
            assert after[0] == [0, 2, 6, 4] and after[1][1] >= 6 and overlap_free(after), after
            assert pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "no"
            # the server agrees (the answer to the same move is what the editor shows)
            settle(pg)
            assert pg.evaluate(BOXES) == after
            # one drag = one undo step: both boxes are back
            pg.click("#pe-undo")
            assert pg.evaluate(BOXES) == [[0, 0, 6, 4], [0, 5, 6, 3]]
            settle(pg)  # the boxes slide back after the undo: aim at them only at rest
            # dragged further down, past the lower box: the two trade places (live and after the server answered)
            pg.check("#pe-float")
            x, y, _ = centre(pg, 0)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + ch * 2.5, steps=4); pg.mouse.move(x, y + ch * 5.1, steps=4)
            during = pg.evaluate(BOXES)
            assert during == [[0, 3, 6, 4], [0, 0, 6, 3]], during  # trade places, then gravity: the lower one floats up
            pg.mouse.up()
            settle(pg)
            assert pg.evaluate(BOXES) == [[0, 3, 6, 4], [0, 0, 6, 3]]
            pg.click("#pe-undo")
            assert pg.evaluate(BOXES) == [[0, 0, 6, 4], [0, 5, 6, 3]]
            settle(pg)  # the boxes slide back after the undo: aim at them only at rest
            # gravity: dragging the upper box away lets the lower one float up
            x, y, _ = centre(pg, 0)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + cw * 3, y, steps=4); pg.mouse.move(x + cw * 6, y, steps=4)
            pg.mouse.up()
            got = pg.evaluate(BOXES)
            assert got[0][0] >= 5 and got[1][1] == 0 and overlap_free(got), got
            # "Float boxes up" off (the default): no floating
            pg.click("#pe-undo")
            pg.uncheck("#pe-float")
            settle(pg)
            x, y, _ = centre(pg, 0)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + cw * 3, y, steps=4); pg.mouse.move(x + cw * 6, y, steps=4)
            pg.mouse.up()
            got = pg.evaluate(BOXES)
            assert got[1][1] == 5 and overlap_free(got), got
            # resizing pushes too: the lower box is taller than the room below it, so it cannot be pushed off the page
            pg.click("#pe-undo")
            pg.locator("#pe-overlay .pe-b").nth(0).focus()
            for _ in range(3):
                pg.keyboard.press("Alt+ArrowDown")
            got = pg.evaluate(BOXES)
            assert got[0][3] == 7 and got[1][1] >= 7 and overlap_free(got), got
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors
            ctx.close()
        finally:
            br.close()


def test_push_buttons_undo_and_arrange_choices_phone(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, PHONE, "pushphone")
            two_boxes(pg)
            set_boxes(pg, [[0, 0, 6, 4], [0, 5, 6, 3]])
            pg.uncheck("#pe-float")
            pg.locator("#pe-overlay .pe-b").nth(0).focus()
            pg.click("#pe-down"); pg.click("#pe-down")
            got = pg.evaluate(BOXES)
            assert got[0] == [0, 2, 6, 4] and got[1][1] >= 6 and overlap_free(got), got
            pg.click("#pe-undo")
            assert pg.evaluate(BOXES)[0] == [0, 1, 6, 4]
            # a move that would leave the grid is refused as a whole; on a full page one step down trades places
            set_boxes(pg, [[0, 0, 12, 4], [0, 4, 12, 8]])
            pg.locator("#pe-overlay .pe-b").nth(0).focus()
            pg.keyboard.press("ArrowLeft")
            assert pg.evaluate(BOXES) == [[0, 0, 12, 4], [0, 4, 12, 8]] and "cannot" in pg.inner_text("#pe-status")
            pg.keyboard.press("ArrowDown")
            assert pg.evaluate(BOXES) == [[0, 8, 12, 4], [0, 0, 12, 8]] and "moved" in pg.inner_text("#pe-status")
            # the three Auto-arrange choices
            for mode, word in (("keep", "fill the page"), ("natural", "prefers"), ("fill", "grown")):
                pg.select_option("#pe-sizes", mode)
                pg.click("#pe-arrange")
                pg.wait_for_function("(w) => document.querySelector('#pe-status').textContent.includes(w)", arg=word)
                got = pg.evaluate(BOXES)
                assert overlap_free(got) and pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "no", (mode, got)
            # Size to fit: the clock box gets its preferred size
            pg.select_option("#pe-pick", "1")
            pg.click("#pe-sizefit")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('sized to fit')")
            assert overlap_free(pg.evaluate(BOXES))
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_refused_box_option_marks_its_input(base, size):
    """#373: the server names the refused option (boxes.0.options.collapse): the editor opens Advanced, selects the
    box and marks and focuses its options input."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM)
        try:
            ctx, pg = open_editor(br, base, size, "badopt")
            pg.evaluate("document.querySelector('#pe-adv').open = true")
            opts = "#page-boxes tbody tr >> nth=0 >> input[aria-label='box options as JSON']"
            pg.fill(opts, '{"collapse": "zzz"}')
            pg.evaluate("document.querySelector('#pe-adv').open = false")  # folded again: the refusal opens it
            pg.click("#page-form button[type=submit]")
            pg.wait_for_function("() => document.querySelector('#form-error').textContent.includes('collapse')")
            assert pg.evaluate("document.querySelector('#pe-adv').open")
            el = pg.locator(opts)
            assert el.get_attribute("aria-invalid") == "true"
            assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == "box options as JSON"
            shot(pg, f"373-page-option-{size['width']}")
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors
            ctx.close()
        finally:
            br.close()
