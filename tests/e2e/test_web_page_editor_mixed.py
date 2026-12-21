"""The page editor with a page of mixed boxes (issue #317, follow-up of #242): fast drags and resizes end exactly on the
saved `at:` values and the server's preview; selecting any kind of box (note, QR code, value ...) never re-wraps the
Selected box panel, so the preview never changes size under the pointer. 1280x800 and 390x844.

``TTYWALL_E2E_VIDEO=<dir>`` (opt-in, never set in CI) records a video of each test here (Playwright
``record_video_dir``; needs ``playwright install ffmpeg``) as ``<dir>/<test>-<size>.webm``, to watch the fast drags
and resizes for flicker or jumps (issue #412)."""

from __future__ import annotations

import os
import random
import re
from pathlib import Path

import pytest

from tests.e2e.helpers import settle
from tests.e2e.test_web_page_editor import (BOXES, CHROMIUM, DESKTOP, PHONE, base, cell_px, centre,  # noqa: F401
                                            open_editor, overlap_free, sync_playwright)
from tests.e2e.test_web_page_editor_drag import STAGE, UNDO, drag

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")

# (widget, at, options): 10 boxes of different kinds on a 24 x 16 grid
MIXED = [
    ("problems", [0, 0, 10, 8], None),
    ("clk.clock", [10, 0, 6, 4], None),
    ("note", [16, 0, 8, 4], {"text": "Rack 4, door code on the sticker", "align": "center", "colour": "amber", "bold": True}),
    ("qr", [10, 4, 6, 6], {"text": "https://example.com/wiki"}),
    ("value", [16, 4, 8, 6], {"fact": "clk.offset", "label": "Offset"}),
    ("note", [0, 8, 6, 4], {"text": "555 0100", "big": True}),
    ("strip", [6, 10, 10, 2], None),
    ("messages", [16, 10, 8, 6], None),
    ("clk.clock", [0, 12, 8, 4], None),
    ("note", [8, 12, 8, 4], {"text": "Second note", "valign": "middle"}),
]
SEL_ROW = "(() => { const r = document.querySelector('#pe-sel > p.actions'); return r ? r.getBoundingClientRect().height : -1; })()"
SEL_PANEL = "(() => document.querySelector('#pe-selgroup').getBoundingClientRect().height)()"
GRID = {"cols": 24, "rows": 16}


def put_page(pg, page_id, boxes):
    page = {"grid": GRID, "boxes": [dict({"widget": w, "at": a}, **({"options": o} if o else {})) for w, a, o in boxes]}
    err = pg.evaluate("""async ([id, page]) => {
      const r = await fetch('api/v1/pages/' + id, {method: 'PUT', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content},
        body: JSON.stringify(page)});
      return r.ok ? '' : await r.text(); }""", [page_id, page])
    assert err == "", err
    pg.reload()
    pg.locator("#pages tbody tr", has_text=page_id).locator("button:has-text('Edit')").click()
    pg.wait_for_selector(f"#pe-overlay .pe-b >> nth={len(boxes) - 1}")
    pg.wait_for_function("() => document.querySelector('#pe-stage').style.width")
    pg.wait_for_selector("#preview span")
    pg.wait_for_timeout(500)


def mixed(pg, name):
    put_page(pg, name + str(random.randrange(10 ** 9)), MIXED)
    assert pg.evaluate(BOXES) == [a for _, a, _ in MIXED]


def saved_at(pg, page_id):
    return pg.evaluate("""async (id) => { const r = await fetch('api/v1/pages', {credentials: 'same-origin'}); const j = await r.json();
      const l = Array.isArray(j) ? j : (j.pages || j.items || Object.values(j)[0]); return l.find(p => p.id === id); }""", page_id)


@pytest.fixture(params=[(DESKTOP, "desk"), (PHONE, "phone")], ids=["1280x800", "390x844"])
def editor(request, base):  # noqa: F811
    size, name = request.param
    video = os.environ.get("TTYWALL_E2E_VIDEO") or None
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "x", video=video)
            pg.click("#page-cancel")
            pg.name = name
            yield pg
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors
            ctx.close()  # the video file is complete only after the context is closed
            if video and pg.video:
                test = re.sub(r"\W+", "_", request.node.originalname)
                Path(pg.video.path()).replace(Path(video) / f"{test}-{size['width']}x{size['height']}.webm")
        finally:
            br.close()


def test_selecting_any_kind_of_box_never_rewraps_the_tools_or_resizes_the_preview(editor):
    pg = editor
    mixed(pg, "mx")
    panel0, stage = pg.evaluate(SEL_PANEL), pg.evaluate(STAGE)  # nothing selected yet
    pg.locator("#pe-overlay .pe-b").nth(0).click()
    row, panel = pg.evaluate(SEL_ROW), pg.evaluate(SEL_PANEL)
    for i in range(len(MIXED)):
        pg.locator("#pe-overlay .pe-b").nth(i).click(force=True)
        pg.wait_for_timeout(120)
        w = pg.locator("#pe-widget").input_value()
        assert w == MIXED[i][0], (i, w)
        # the widget/title/collapse row stays on one line (one line = the height of the first selected box's row)
        assert pg.evaluate(SEL_ROW) == row, (i, MIXED[i][0], pg.evaluate(SEL_ROW), row)
        if pg.name == "desk":
            assert pg.evaluate(SEL_PANEL) == panel == panel0, (i, MIXED[i][0], pg.evaluate(SEL_PANEL), panel, panel0)
            assert pg.evaluate(STAGE) == stage, (i, MIXED[i][0], pg.evaluate(STAGE), stage)


# pointer drags are a desktop gesture; the phone uses buttons and handles with touch (test_web_page_editor_drag).
# Desktop only by parametrization, not pytest.skip: the CI job "Browser tests" fails on any skipped browser test.
@pytest.mark.parametrize("editor", [(DESKTOP, "desk")], ids=["1280x800"], indirect=True)
def test_fast_drags_and_resizes_end_on_the_saved_values_and_the_servers_preview(editor):
    pg = editor
    page_id = "fast" + str(random.randrange(10 ** 9))
    put_page(pg, page_id, MIXED)
    # record every preview the editor asks the server for: the last one must be of the final layout and on screen
    pg.evaluate("""() => { const f = window.fetch; window.__pv = [];
      window.fetch = function (u, o) { const p = f.apply(this, arguments);
        if (String(u).endsWith('pages/preview')) p.then(r => r.clone().json()).then(d => window.__pv.push([JSON.parse(o.body), d]), () => {});
        return p; }; }""")
    rng = random.Random(317)
    cw, ch = cell_px(pg)
    for n in range(14):
        boxes = pg.evaluate(BOXES)
        i = rng.randrange(len(boxes))
        b = pg.locator("#pe-overlay .pe-b").nth(i)
        if n % 2:  # a resize by an edge or a corner
            b.click(force=True)
            z = rng.choice(["e", "s", "w", "n", "se", "nw", "ne", "sw"])
            hb = pg.locator(f"#pe-overlay .pe-b.sel .pe-h[data-z={z}]").bounding_box()
            x, y = hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2
        else:
            x, y, _ = centre(pg, i)
        tr = []
        drag(pg, x, y, rng.uniform(-6, 6) * cw, rng.uniform(-6, 6) * ch, steps=6, trace=tr)  # quick: no waiting between gestures
        assert all(overlap_free(t) for t in tr), (n, tr)
        if n % 5 == 4:
            pg.keyboard.press("Control+z")
            pg.keyboard.press("Control+Shift+z")
        assert pg.evaluate("document.querySelector('#pe-overlay .pe-b.lift')") is None
    settle(pg)
    final = pg.evaluate(BOXES)
    assert overlap_free(final) and pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "no"
    # the overlay, the rows of the box table, the server's preview of those rows and, after Apply, the saved page agree
    overlay = pg.evaluate("""() => { const s = document.querySelector('#pe-stage').getBoundingClientRect(), c = +document.querySelector('#page-cols').value,
      r = +document.querySelector('#page-rows').value, cw = s.width / c, ch = s.height * (65 / 67) / r;
      return Array.from(document.querySelectorAll('#pe-overlay .pe-b')).map(b => { const q = b.getBoundingClientRect();
        return [Math.round((q.x - s.x) / cw), Math.round((q.y - s.y) / ch), Math.round(q.width / cw), Math.round(q.height / ch)]; }); }""")
    assert overlay == final, (overlay, final)
    # the server's preview: the last answer is for the final boxes, and it is what the preview shows (no stale picture)
    pg.wait_for_function("() => window.__pv.length > 0")
    sent, shown = pg.evaluate("""() => { const [req, d] = window.__pv[window.__pv.length - 1];
      return [req.page.boxes.map(b => b.at), d.lines.map(l => l.map(r => r[0]).join('')).join('\\n') + '\\n'
              === document.querySelector('#preview').textContent]; }""")
    assert sent == final and shown, (sent, final, shown)
    pg.click("#page-apply") if pg.locator("#page-apply").count() else pg.click("text=Apply")
    pg.wait_for_timeout(600)
    saved = saved_at(pg, page_id)["page"]
    assert [b["at"] for b in saved["boxes"]] == final, (saved["boxes"], final)
    pg.reload()
    pg.locator("#pages tbody tr", has_text=page_id).locator("button:has-text('Edit')").click()
    pg.wait_for_selector(f"#pe-overlay .pe-b >> nth={len(MIXED) - 1}")
    assert pg.evaluate(BOXES) == final
