"""#567: the extra calendars' addresses move with their rows (``secret_moves`` on PUT /plugins/<id>)."""
from __future__ import annotations

import pytest

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config

ROWS = [{"name": "A"}, {"name": "B"}, {"name": "C"}]


@pytest.fixture
async def cenv():
    e = await build_env(config=build_config({}))
    await e.login()
    st, _ = await call(e, "post", "plugins", {"id": "cal", "type": "calendar", "config": {"calendars": ROWS},
                                               "secrets": {"url": "https://example.com/m.ics", "url2": "https://example.com/a.ics",
                                                           "url3": "https://example.com/b.ics", "url4": "https://example.com/c.ics"}})
    assert st == 201
    yield e
    await e.client.close()
    e.settings.close()


def sec(e, n):
    return e.settings.get_secret("plugins", "cal", n)


async def test_swap_and_remove(cenv):
    e = cenv
    # rows A, B, C -> C, A (B removed): url2 <- url4, url3 <- url2, url4 deleted
    st, _ = await call(e, "put", "plugins/cal", {"config": {"calendars": [{"name": "C"}, {"name": "A"}]},
                                                  "secret_moves": {"url2": "url4", "url3": "url2", "url4": None}})
    assert st == 200
    assert sec(e, "url") == "https://example.com/m.ics"
    assert sec(e, "url2") == "https://example.com/c.ics" and sec(e, "url3") == "https://example.com/a.ics"
    assert sec(e, "url4") is None


async def test_typed_wins_and_bad_names(cenv):
    e = cenv
    st, _ = await call(e, "put", "plugins/cal", {"config": {"calendars": ROWS}, "secrets": {"url2": "https://example.com/new.ics"},
                                                  "secret_moves": {"url2": "url3", "url3": "url2"}})
    assert st == 200 and sec(e, "url2") == "https://example.com/new.ics" and sec(e, "url3") == "https://example.com/a.ics"
    for bad in ({"url": "url2"}, {"url2": "password"}, {"url9": None}, {"url2": ["url3"]}, [1]):
        st, _ = await call(e, "put", "plugins/cal", {"config": {"calendars": ROWS}, "secret_moves": bad})
        assert st in (400, 422), bad
