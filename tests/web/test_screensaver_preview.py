"""#537: the screensaver preview of the web interface (POST /api/v1/screensaver/preview). Synthetic data only."""
from __future__ import annotations

from pathlib import Path

import pytest

from ttywall.render import themes
from ttywall.render.themes import BUILTIN
from ttywall.web.clientpack import saver_pictures_digest
from tests.web.test_m11 import call, wenv  # noqa: F401 - the fixture


@pytest.mark.parametrize("style", ["rain", "starfield"])
async def test_preview_draws_the_saver_and_a_status_line(wenv, style):  # noqa: F811
    st, d = await call(wenv, "post", "screensaver/preview", {"style": style, "cols": 80, "rows": 24})
    assert st == 200 and (d["cols"], d["rows"], d["style"]) == (80, 24, style)
    assert len(d["lines"]) == 24 and len(d["palette"]) >= 16
    text = "".join("".join(r[0] for r in line) for line in d["lines"])
    assert "all clear since" in text and text.strip() != ""


async def test_preview_is_deterministic_and_takes_a_theme(wenv):  # noqa: F811
    a = (await call(wenv, "post", "screensaver/preview", {"style": "rain", "cols": 60, "rows": 12}))[1]
    b = (await call(wenv, "post", "screensaver/preview", {"style": "rain", "cols": 60, "rows": 12}))[1]
    assert a["lines"][3:] == b["lines"][3:]
    st, d = await call(wenv, "post", "screensaver/preview", {"style": "rain", "cols": 60, "rows": 12, "theme": "amber"})
    assert st == 200 and d["theme"] == "amber"


@pytest.mark.parametrize("body", [{"style": "off"}, {"style": "nosuch"}, {}, {"style": "rain", "cols": 30, "rows": 24},
                                  {"style": "rain", "cols": 80, "rows": 5}, {"style": "rain", "display": "nobody"}])
async def test_preview_refuses_bad_input(wenv, body):  # noqa: F811
    assert (await call(wenv, "post", "screensaver/preview", body))[0] in (404, 422)


async def test_preview_of_a_display_uses_its_size_and_its_theme(wenv):  # noqa: F811
    e = wenv
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    e.ctx.displays.record_seen(row.id, None, hello={"cols": 100, "rows": 30})
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "theme", "theme": "amber"}))[0] == 200
    st, d = await call(e, "post", "screensaver/preview", {"style": "starfield", "display": row.id})
    assert st == 200 and (d["cols"], d["rows"], d["theme"]) == (100, 30, "amber")
    st, d = await call(e, "post", "screensaver/preview", {"style": "starfield", "display": row.id, "theme": "dark16"})
    assert st == 200 and d["theme"] == "dark16"


async def test_preview_of_a_display_is_thinned_by_its_byte_budget(wenv):  # noqa: F811
    e = wenv
    row, _ = e.ctx.displays.create("wall-b", actor="t")
    e.ctx.displays.record_seen(row.id, None, hello={"cols": 100, "rows": 30})

    async def stars():
        st, d = await call(e, "post", "screensaver/preview", {"style": "starfield", "display": row.id})
        assert st == 200
        return sum(1 for line in d["lines"][1:] for r in line for ch in r[0] if ch != " ")

    full = await stars()
    st, _ = await call(e, "put", f"displays/{row.id}/assignment", {"screensaver": {"style": "starfield", "max_kbytes": 4}})
    assert st == 200
    assert await stars() < full


async def test_external_saver_preview_pages_and_a_failing_one(wenv, monkeypatch):  # noqa: F811
    """#89: a saver of the operator's is offered and previewed like a built-in one; one that raises answers 422."""
    from ttywall.plugin_api import Screensaver
    import time

    from ttywall.render import extsaver
    from ttywall.web import api_layout
    from ttywall.web.pages import make_env

    class Line(Screensaver):
        api, name, title = 1, "line", "a <line>"

        def draw(self, canvas):
            canvas.text(0, 0, "external saver")

    class Boom(Line):
        name = "boom"

        def draw(self, canvas):
            raise RuntimeError("boom")

    class Slow(Line):
        name = "slow"

        def step(self):
            time.sleep(0.02)

    monkeypatch.setattr(api_layout, "SAVER_PREVIEW_SECONDS", 0.05)
    extsaver.register(Line, "test")
    extsaver.register(Boom, "test")
    try:
        st, d = await call(wenv, "post", "screensaver/preview", {"style": "x-line", "cols": 60, "rows": 12})
        assert st == 200 and "external saver" in "".join(r[0] for line in d["lines"] for r in line)
        assert (await call(wenv, "post", "screensaver/preview", {"style": "x-boom", "cols": 60, "rows": 12}))[0] == 422
        extsaver.register(Slow, "test")
        assert (await call(wenv, "post", "screensaver/preview", {"style": "x-slow", "cols": 60, "rows": 12}))[0] == 422
        extsaver.unregister("x-slow")
        assert (await call(wenv, "post", "screensaver/preview", {"style": "x-gone", "cols": 60, "rows": 12}))[0] == 422
        out = make_env().from_string("{% for s, t in external_savers() %}{{ s }}={{ t }};{% endfor %}").render()
        assert out == "x-boom=a &lt;line&gt;;x-line=a &lt;line&gt;;"
    finally:
        extsaver.unregister("x-line")
        extsaver.unregister("x-boom")


async def test_options_of_an_external_saver_are_checked_kept_and_previewed(wenv):  # noqa: F811
    from ttywall.plugin_api import Screensaver
    from ttywall.render import extsaver

    class Word(Screensaver):
        api = 1
        name = "word"
        options_schema = {"properties": {"word": {"type": "string", "default": "hello", "maxLength": 10}}}

        def start(self, ctx):
            self.word = ctx.options["word"]

        def draw(self, canvas):
            canvas.text(0, 0, self.word, 7)

    e = wenv
    row, _ = e.ctx.displays.create("wall-o", actor="t")
    e.ctx.displays.record_seen(row.id, None, hello={"cols": 60, "rows": 12})

    async def text(**body):
        st, d = await call(e, "post", "screensaver/preview", {"style": "x-word", "display": row.id, **body})
        return st, "".join(r[0] for line in d["lines"] for r in line) if st == 200 else d

    async def put(options):
        return (await call(e, "put", f"displays/{row.id}/assignment",
                           {"screensaver": {"style": "x-word", "options": options}}))[0]

    extsaver.register(Word, "test")
    try:
        assert "hello" in (await text())[1]
        assert await put({"x-word": {"word": "saved"}, "x-gone": {"a": 1}}) == 200
        assert "saved" in (await text())[1]                                  # the display's own
        assert "typed" in (await text(options={"word": "typed"}))[1]        # the form's
        assert (await text(options={"word": "much too long"}))[0] == 422
        st, doc = await call(e, "get", f"displays/{row.id}")
        assert doc["screensaver"]["options"] == {"x-word": {"word": "saved"}, "x-gone": {"a": 1}}
        for bad in ({"x-word": {"word": 5}}, {"x-word": {"nope": 1}}, {"x-word": 1}, [], {"rain": {"a": 1}},
                    {"x-gone": {"a": [1]}}):
            assert await put(bad) == 422, bad
        assert await put({"x-word": {"word": ""}}) == 200                   # empty = the default again
        assert "hello" in (await text())[1]
    finally:
        extsaver.unregister("x-word")


async def test_preview_shows_the_picture_a_graphics_display_draws(wenv, monkeypatch):  # noqa: F811
    """#89: in graphics mode the display draws the saver itself; the preview answers with a still of that."""
    e = wenv
    row, _ = e.ctx.displays.create("wall-p", actor="t")
    e.ctx.displays.record_seen(row.id, None, hello={"cols": 100, "rows": 30})

    async def pixel(style="fire", **body):
        st, d = await call(e, "post", "screensaver/preview", {"style": style, "display": row.id, **body})
        assert st == 200
        return d["pixel"]

    assert await pixel() is None                                        # a text display
    assert await pixel(mode="graphics") == {"src": "static/savers/fire-dark16.webp", "exact": True}
    assert await pixel(mode="graphics", theme="amber") == {"src": "static/savers/fire-amber.webp", "exact": True}
    assert await pixel(mode="graphics", theme="light16") == {"src": "static/savers/fire-dark16.webp", "exact": True}
    st, _ = await call(e, "post", "screensaver/preview", {"style": "fire", "cols": 60, "rows": 12, "mode": "pixels"})
    assert st == 422
    custom = {"theme_doc": {"palette": list(BUILTIN["green"].palette)}}
    assert await pixel(mode="graphics", **custom) == {"src": "static/savers/fire-dark16.webp", "exact": False}
    st, d = await call(e, "post", "screensaver/preview", {"style": "plasma", "cols": 60, "rows": 12, "mode": "graphics"})
    assert st == 200 and d["pixel"]["src"] == "static/savers/plasma-dark16.webp"

    # a connected client that lists some styles only
    monkeypatch.setattr(e.ctx.registry, "client_savers", lambda did: frozenset({"snow"}), raising=False)
    assert await pixel(mode="graphics") is None
    assert await pixel("snow", mode="graphics") is not None


def test_the_saver_pictures_are_complete_and_drawn_from_this_code():
    """Stale or missing: run scripts/gfx-screenshots.py --savers-only."""
    from ttywall.core.screensaver import PIXEL_SAVERS

    folder = Path(__file__).resolve().parents[2] / "src" / "ttywall" / "web" / "static" / "savers"
    want = {f"{s}-{t}.webp" for s in PIXEL_SAVERS for t in BUILTIN if t != "light16"}
    assert {p.name for p in folder.glob("*.webp")} == want
    assert (folder / "source.sha256").read_text().strip() == saver_pictures_digest(themes)
