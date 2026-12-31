"""#760: one pattern for Save, unsaved changes, Add and empty lists (docs/INTERFACES.md 37).
``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.helpers import section
from tests.e2e.test_web_theme_view import CHROMIUM, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

# prevented = the page asks before it is left
ASKS = "() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; }"


def primary_at_right(pg, form):
    """A dialog footer: Cancel first, the primary Save last."""
    texts = pg.eval_on_selector_all(f"{form} p.modal-actions button", "bs => bs.map(b => b.textContent.trim())")
    assert texts[-2:] == ["Cancel", "Save"], texts


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_save_add_and_empty_states(base, size):  # noqa: F811
    tag = f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            _ctx, pg = login(br, base, size)

            # an empty list: a sentence and the first step, which is the heading's own button
            pg.goto(base + "walls")
            pg.wait_for_selector("#walls td.empty:has-text('no walls yet')")
            assert not pg.is_visible("#walls thead")
            shot(pg, f"forms-walls-empty-{tag}")
            pg.click("#walls td.empty button")
            pg.wait_for_selector(".modal #wall-form")
            primary_at_right(pg, "#wall-form")
            assert not pg.evaluate(ASKS)
            pg.fill("#w-id", "lobby")
            assert pg.evaluate(ASKS)
            shot(pg, f"forms-wall-dialog-{tag}")
            pg.keyboard.press("Escape")
            pg.get_by_role("button", name="Discard changes").click()
            pg.wait_for_selector("#wall-edit", state="hidden")
            assert not pg.evaluate(ASKS)

            # a configuration that is managed outside: no first step that would be refused, but the reason
            def managed(route):
                r = route.fetch()
                body = r.text()
                assert '"locked": false' in body
                route.fulfill(response=r, body=body.replace('"locked": false', '"locked": true'))
            pg.route("**/walls", lambda rt: managed(rt) if rt.request.resource_type == "document" else rt.continue_())
            pg.goto(base + "walls")
            pg.wait_for_selector("#walls td.empty .empty-why:has-text('configuration file')")
            assert pg.is_disabled("#wall-new") and pg.is_hidden("#walls td.empty button")
            pg.unroute("**/walls")

            # a page form: the bar counts, Discard undoes, leaving asks
            pg.goto(base + "settings#mqtt")
            pg.wait_for_load_state("load")
            section(pg, "mqtt")
            assert pg.inner_text("#mqtt-form .savebar button[type=submit]") == "Save"
            assert not pg.evaluate(ASKS)
            pg.fill("#m-host", "mqtt.example.net")
            assert pg.inner_text("#mqtt-form .savebar-state") == "1 unsaved change"
            assert pg.evaluate(ASKS)
            shot(pg, f"forms-mqtt-{tag}")
            pg.click("#mqtt-form .savebar-discard")
            assert pg.input_value("#m-host") == "" and not pg.evaluate(ASKS)

            section(pg, "backup")
            pg.wait_for_selector("#backup-list td.empty button")
            pg.fill("#bs-keep", "3" if size["width"] > 640 else "4")   # one server for both sizes
            assert pg.inner_text("#backup-schedule .savebar-state") == "1 unsaved change"
            pg.click("#backup-schedule button[type=submit]")
            pg.wait_for_selector("#backup-schedule .savebar-state:has-text('Saved.')")
            assert not pg.evaluate(ASKS)

            # a dialog that is saved reloads without a question
            pg.goto(base + "schedules")
            pg.wait_for_selector("#schedules td.empty:has-text('no schedules yet')")
            pg.click("#schedules td.empty button")
            pg.wait_for_selector(".modal #sched-form")
            primary_at_right(pg, "#sched-form")
            asked = []
            pg.on("dialog", lambda d: (asked.append(d.type), d.accept()))
            pg.fill("#sched-id", "night"); pg.fill("#sched-start", "22:00"); pg.fill("#sched-end", "06:00")
            pg.select_option("#set-screen", "off")
            with pg.expect_navigation():
                pg.click("#sched-form button[type=submit]")
            pg.wait_for_selector("#schedules tr[data-id=night]")
            assert not asked
            pg.evaluate("fetch('api/v1/schedules/night', {method: 'DELETE', headers: {'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}})")   # one server, two sizes

            # server-rendered and script-built lists share the empty state
            for path, sel, words in (("settings#webhooks", "#hooks-table", "no webhooks yet"),
                                     ("settings#viewer-keys", "#vk-table", "no viewer keys yet"),
                                     ("sources", "#sources-admin", "no sources yet")):
                pg.goto(base + path)
                pg.wait_for_load_state("load")
                if "#" in path:
                    section(pg, path.split("#")[1])
                if pg.locator(f"{sel} tr[data-id]").count() == 0:
                    pg.wait_for_selector(f"{sel} td.empty:has-text('{words}')")
                    shot(pg, f"forms-{path.split('#')[-1]}-{tag}")
                assert pg.evaluate("() => document.documentElement.scrollWidth - innerWidth") <= 1, path
            assert not pg.errors, pg.errors
        finally:
            br.close()
