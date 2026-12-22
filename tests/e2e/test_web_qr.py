"""The core ``qr`` widget (#132) in the page editor: it is in the widget list, a new qr box starts as a link, the
preview draws modules, and the page saves. At 1280x800 and 390x844.

Skipped when /usr/bin/chromium or Playwright is missing."""

from __future__ import annotations

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_qr_box_in_the_editor(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "qr-" + name)
            assert pg.locator("#pe-newwidget option[value=qr]").count() == 1
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowLeft")  # make room next to the first box
            pg.select_option("#pe-newwidget", "qr")
            pg.click("#box-add")
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('\\u2588')"
                                 " || document.querySelector('#preview').textContent.includes('qr: needs')")
            shot(pg, "qr-editor-" + name)
            pg.select_option("#pe-qr-scale", "auto")
            pg.wait_for_function("() => [...document.querySelectorAll('#page-boxes input')].some(i => /\"scale\": ?\"auto\"/.test(i.value))")
            pg.select_option("#pe-qr-scale", "3")
            pg.wait_for_function("() => [...document.querySelectorAll('#page-boxes input')].some(i => /\"scale\": ?3/.test(i.value))")
            pg.select_option("#pe-qr-scale", "")
            pg.wait_for_function("() => ![...document.querySelectorAll('#page-boxes input')].some(i => /scale/.test(i.value))")
            pg.select_option("#pe-qr-pixels", "off")
            pg.wait_for_function("() => [...document.querySelectorAll('#page-boxes input')].some(i => /\"pixels\": ?\"off\"/.test(i.value))")
            pg.select_option("#pe-qr-pixels", "")
            pg.wait_for_function("() => ![...document.querySelectorAll('#page-boxes input')].some(i => /pixels/.test(i.value))")
            shot(pg, "qr-editor-scale-" + name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(f"#pages tbody tr:has-text('qr-{name}')")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_wifi_password_is_write_only_in_the_editor(base, size, name):  # noqa: F811
    pw = "e2e-wifi-pass-9876"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "wifi-" + name)
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowLeft")
            pg.select_option("#pe-newwidget", "qr")
            pg.click("#box-add")
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")
            pg.select_option("#pe-pick", value="1")
            pg.evaluate("document.querySelector('#pe-adv').open = true")
            pg.locator("#page-boxes input[aria-label='box options as JSON']").last.fill(
                '{"type": "wifi", "ssid": "guest", "scale": "auto"}')
            pg.wait_for_selector("#pe-qr:not([hidden])")
            assert pg.locator("#pe-qr-set").is_enabled()  # #415: typed before the first save, kept on the server
            pg.fill("#pe-qr-pw", pw)
            pg.click("#pe-qr-set")
            pg.wait_for_function("() => document.querySelector('#pe-qr-state').textContent.startsWith('stored')")
            assert pg.input_value("#pe-qr-pw") == "" and pw not in pg.inner_text("#page-form")
            assert "password_secret" in pg.locator("#page-boxes input[aria-label='box options as JSON']").last.input_value()
            with pg.expect_navigation():  # the row may be there already: wait for the reload after the save
                pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(f"#pages tbody tr:has-text('wifi-{name}')")
            body = pg.evaluate("() => fetch('api/v1/pages').then(r => r.text())")
            assert pw not in body and "password_secret" in body
            pg.click(f"#pages tbody tr[data-id='wifi-{name}'] button:has-text('Edit')")
            pg.wait_for_selector(".modal.modal-editor #page-form")
            pg.wait_for_selector("#preview span")
            pg.select_option("#pe-pick", value="1")
            pg.wait_for_selector("#pe-qr:not([hidden])")
            pg.fill("#pe-qr-pw", pw)
            pg.click("#pe-qr-set")
            pg.wait_for_function("() => document.querySelector('#pe-qr-pw').value === ''")
            pg.evaluate("document.querySelector('#pe-adv').open = true")
            page_text = pg.inner_text("#page-form")
            assert pw not in page_text and "password_secret" in pg.locator(
                "#page-boxes input[aria-label='box options as JSON']").last.input_value()
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('\\u2588')"
                                 " || document.querySelector('#preview').textContent.includes('\\u2580')")
            shot(pg, "qr-wifi-password-" + name)
            with pg.expect_navigation():  # the row may be there already: wait for the reload after the save
                pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(f"#pages tbody tr:has-text('wifi-{name}')")
            body = pg.evaluate("(id) => fetch('api/v1/pages').then(r => r.text())", f"wifi-{name}")
            assert pw not in body, "password leaked"
            assert "password_secret" in body, body[-600:]
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_pending_password_survives_a_rename_and_draws_in_the_preview(base, size, name):  # noqa: F811
    """#462: guest -> guest-wifi after the password was typed, before the first save."""
    pw = "e2e-rename-pass-5432"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "guest-" + name)
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowLeft")
            pg.select_option("#pe-newwidget", "qr")
            pg.click("#box-add")
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")
            pg.select_option("#pe-pick", value="1")
            pg.evaluate("document.querySelector('#pe-adv').open = true")
            pg.locator("#page-boxes input[aria-label='box options as JSON']").last.fill(
                '{"type": "wifi", "ssid": "example-guest", "scale": "auto"}')
            pg.wait_for_selector("#pe-qr:not([hidden])")
            pg.fill("#pe-qr-pw", pw)
            pg.click("#pe-qr-set")
            pg.wait_for_function("() => document.querySelector('#pe-qr-state').textContent.startsWith('stored')")
            pg.wait_for_function("() => !document.querySelector('#preview').textContent.includes('entered again')")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('\\u2588')"
                                 " || document.querySelector('#preview').textContent.includes('\\u2580')"
                                 " || document.querySelector('#preview').textContent.includes('qr: needs')")
            assert pw not in pg.inner_text("#page-form")
            pg.fill("#page-id", "guest-wifi-" + name)
            pg.click("#page-apply")  # straight from the Name field: the save waits for the move
            pg.wait_for_function("() => document.querySelector('#page-apply') && !document.querySelector('#page-apply').disabled")
            pg.wait_for_function("() => /saved/.test(document.body.innerText)")
            body = pg.evaluate("() => fetch('api/v1/pages').then(r => r.text())")
            assert "password_secret" in body and pw not in body
            assert "enter the password again" not in pg.inner_text("body")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
