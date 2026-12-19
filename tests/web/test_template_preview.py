"""#200: POST /api/v1/pages/template-preview: the filled text with the mistakes of each placeholder; admins only."""
from __future__ import annotations

from tests.web.test_m11 import call, wenv  # noqa: F401 - the fixture


async def test_preview_fills_and_reports(wenv):  # noqa: F811
    st, d = await call(wenv, "post", "pages/template-preview", {"text": "a {{ 1 + 2 }}\n{{ 1 / 0 }} {{ ghost.x }}"})
    assert st == 200 and d["lines"][0] == "a 3" and len(d["errors"]) == 2


async def test_preview_needs_text(wenv):  # noqa: F811
    assert (await call(wenv, "post", "pages/template-preview", {}))[0] == 400


async def test_preview_reports_syntax(wenv):  # noqa: F811
    st, d = await call(wenv, "post", "pages/template-preview", {"text": "x {{ 1 + }}"})
    assert st == 200 and d["syntax"] and "{{ 1 + }}" in d["syntax"][0]
    assert (await call(wenv, "post", "pages/template-preview", {"text": "ok {{ 1 }}"}))[1]["syntax"] == []


def _page(text):
    return {"boxes": [{"widget": "template", "at": [0, 0, 12, 4], "options": {"text": text}}]}


async def test_save_refuses_a_bad_placeholder(wenv):  # noqa: F811
    st, d = await call(wenv, "put", "pages/tpl", _page("x {{ 1 + }}"))
    assert st == 422 and d["error"]["field"] == "boxes.0.options.text", d
    assert (await call(wenv, "put", "pages/tpl", _page("x {{ 1 + 1 }} {{ ghost.x }}")))[0] in (200, 201, 204)


async def test_import_refuses_a_bad_placeholder(wenv):  # noqa: F811
    y = "pages:\n  tplimp:\n    boxes:\n      - widget: template\n        at: [0, 0, 12, 4]\n        options: {text: 'x {{ 1 + }}'}\n"
    st, d = await call(wenv, "post", "config/import", {"yaml": y, "dry_run": True})
    assert st == 422 and "box 1 (template)" in d["error"]["message"], d
