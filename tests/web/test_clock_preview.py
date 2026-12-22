"""#164: the page editor's picture of the studio clock (POST /api/v1/pages/clock-preview): admins only, options checked
like a save, a 16:9 PNG at the asked width, saving a clock page from the form's shape. Synthetic data only."""
from __future__ import annotations

import base64
import io
import time

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.web.test_m11 import call, wenv  # noqa: E402,F401 - the fixture


def png_of(d):
    assert d["png"].startswith("data:image/png;base64,")
    return Image.open(io.BytesIO(base64.b64decode(d["png"].split(",", 1)[1]))).convert("RGB")


async def test_clock_picture_has_the_colours_asked_for(wenv, monkeypatch):  # noqa: F811
    e = wenv
    at = time.time() // 60 * 60 + 30.5      # mid-minute: just after a new minute the seconds ring has no fully lit dot
    monkeypatch.setattr(time, "time", lambda: at)
    st, d = await call(e, "post", "pages/clock-preview", {"graphics": {"scene": "clock", "colour": "blue", "seconds_ring": "#ff0000",
                                                                         "glow": False}, "width": 480})
    assert st == 200 and (d["width"], d["height"]) == (480, 270)
    im = png_of(d)
    assert im.size == (480, 270)
    cols = set(im.getdata())
    assert (50, 120, 255) in cols and (255, 0, 0) in cols         # blue preset, own ring colour (hour markers stay blue)


@pytest.mark.parametrize("body", [{"graphics": {"scene": "clock", "digits": "pink"}}, {"graphics": {"scene": "clock", "colour": "#123456"}},
                                  {"graphics": {"scene": "clock", "tz": "Mars/Base"}}])
async def test_bad_clock_options_are_refused(wenv, body):  # noqa: F811
    st, d = await call(wenv, "post", "pages/clock-preview", body)
    assert st == 422 and "graphics" in d["error"]["message"]


async def test_the_picture_needs_an_admin_and_a_body(wenv):  # noqa: F811
    e = wenv
    assert (await call(e, "post", "pages/clock-preview", {"width": 300}))[0] == 400
    e.add_user("vera", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer

    c2 = TestClient(TestServer(e.app))
    await c2.start_server()
    d = await e.login("vera", "viewer-password-1", c2)
    r = await c2.post("/api/v1/pages/clock-preview", json={"graphics": {"scene": "clock"}}, headers={"X-CSRF-Token": d["csrf_token"]})
    assert r.status == 403
    await c2.close()


async def test_a_clock_page_from_the_form_saves_and_bad_colours_do_not(wenv):  # noqa: F811
    e = wenv
    page = {"grid": {"cols": 12, "rows": 12}, "boxes": [],
            "graphics": {"scene": "clock", "colour": "amber", "seconds_ring": "#ff2010", "seconds_digits": "off", "ghost": True}}
    st, d = await call(e, "put", "pages/studio", page)
    assert st == 201 and e.ctx.config_getter().pages["studio"]
    bad = {**page, "graphics": {**page["graphics"], "digits": "#12"}}
    st, d = await call(e, "put", "pages/studio2", bad)
    assert st == 422 and "digits" in d["error"]["message"]
