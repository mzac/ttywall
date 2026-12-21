"""#537: the screensaver preview of the web interface (POST /api/v1/screensaver/preview). Synthetic data only."""
from __future__ import annotations

import pytest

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
