"""#200: POST /api/v1/pages/template-preview: the filled text with the mistakes of each placeholder; admins only."""
from __future__ import annotations

from tests.web.test_m11 import call, wenv  # noqa: F401 - the fixture


async def test_preview_fills_and_reports(wenv):  # noqa: F811
    st, d = await call(wenv, "post", "pages/template-preview", {"text": "a {{ 1 + 2 }}\n{{ 1 / 0 }} {{ ghost.x }}"})
    assert st == 200 and d["lines"][0] == "a 3" and len(d["errors"]) == 2


async def test_preview_needs_text(wenv):  # noqa: F811
    assert (await call(wenv, "post", "pages/template-preview", {}))[0] == 400
