"""The box appearance form in the page editor (#92). At 1280x800 and 390x844."""

from __future__ import annotations

import json
import os

import pytest

from tests.e2e.test_web_graph_form import base  # noqa: F401  (the fixture)
from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, open_editor

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def shot_el(pg, name):
    d = os.environ.get("TTYWALL_E2E_SCREENS")
    if d:
        os.makedirs(d, exist_ok=True)
        pg.screenshot(path=os.path.join(d, name + ".png"))  # the viewport, scrolled to the form


OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_appearance_form(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "look-" + name)
            pg.select_option("#pe-pick", "0")
            assert pg.locator("#pe-app").is_visible()
            pg.select_option("#f-app-border", "ascii")
            pg.select_option("#f-app-accent", "cyan")
            pg.select_option("#f-app-padding", "1")
            # the preview is the stock console (no rounded corners there): ascii shows the style took effect
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('+- PROBLEMS')")
            shot(pg, "box-appearance-" + name)
            pg.locator("#pe-app").scroll_into_view_if_needed()
            shot_el(pg, "box-appearance-form-" + name)
            pg.click("#pe-undo")
            assert pg.locator("#f-app-padding").input_value() == ""          # the form follows undo
            pg.select_option("#f-app-padding", "")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_page_defaults_form(base, size, name):  # noqa: F811
    """#535: the default look of a page's boxes is a form of the page editor; the preview shows it."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "defaults-" + name)
            pg.click("#pe-adv > summary")
            pg.select_option("#f-pdef-border", "ascii")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('+- PROBLEMS')")
            pg.locator("#pe-pdef").scroll_into_view_if_needed()
            shot_el(pg, "page-defaults-" + name)
            pg.click("#pe-undo")
            assert pg.locator("#f-pdef-border").input_value() == ""  # undo covers the page's default look
            pg.wait_for_function("() => !document.querySelector('#preview').textContent.includes('+- PROBLEMS')")
            pg.click("#pe-redo")
            assert pg.locator("#f-pdef-border").input_value() == "ascii"
            pg.select_option("#f-pdef-border", "")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_theme_defaults_form(base, size, name):  # noqa: F811
    """#535: the theme editor's default look and the fill role feed the theme preview."""
    from tests.e2e.test_web_page_editor import PW

    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=size)
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "themes")
            pg.click("#themes tbody tr:has-text('dark16') >> button:has-text('Copy')")
            pg.select_option("#f-tdef-border", "ascii")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('+-')")
            assert pg.locator("#theme-roles select[data-role='fill'] option").count() == 9  # (own) + 0-7
            pg.locator("#theme-def-form").scroll_into_view_if_needed()
            shot_el(pg, "theme-defaults-" + name)
            assert errors == [], errors
            ctx.close()
        finally:
            br.close()
