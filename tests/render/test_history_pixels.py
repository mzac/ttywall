"""The pixel version of the core ``history`` graph (#162): the model, the picture at several sizes, tokens, the page
integration and ``pixels: off`` (synthetic data)."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, info
from ttywall.core.pageoptions import check_pages
from ttywall.core.state import Series, Snapshot, Store
from ttywall.plugins.base import PixelEnv
from ttywall.render import historypixels as HP
from ttywall.render.gfx import historypic
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS

ENV = PixelEnv(source="", fg=(234, 237, 243), bg=(10, 13, 19), accent=(0, 200, 200))
ROWS = [{"label": "House power", "source": "energy", "series": "power", "unit": "W", "digits": 0,
         "thresholds": {"warn": 3000, "crit": 4500}},
        {"label": "Cluster CPU", "source": "k8s", "series": "cpu", "unit": "%", "min": 0, "max": 100, "style": "line"},
        {"label": "Temperature", "source": "wx", "fact": "temp_history", "unit": "C", "digits": 1}]
OPT = {"rows": ROWS, "hours": 24}


def mk(clock=None, power_last=3600.0) -> Store:
    s = Store(clock=clock or FakeClock(T0))
    for sid in ("energy", "k8s", "wx"):
        s.register_source(sid, 60, widgets={})
    pw = tuple((T0 - 86400 + i * 300, 800.0 + (i % 48) * 40) for i in range(288)) + ((T0, power_last),)
    cpu = tuple((T0 - 86400 + i * 60, 20.0 + (i % 120) / 3) for i in range(1440) if not 600 <= i < 700)  # a gap
    s.publish("energy", Snapshot(series=(Series("power", "W", pw),)))
    s.publish("k8s", Snapshot(series=(Series("cpu", "%", cpu),)))
    s.publish("wx", Snapshot(facts={"temp_history": [8.0 + i / 10 for i in range(60)], "history_hours": 24}))
    s.tick()
    return s


def test_model_reads_rows_from_several_sources():
    m = HP.history_model(mk(), ROWS, OPT, T0)
    assert [r.label for r in m.rows] == ["House power", "Cluster CPU", "Temperature"]
    power, cpu, temp = m.rows
    assert power.now_txt == "3600 W" and power.level == 1 and power.warn == 3000
    assert len(cpu.pts) <= HP.MAX_POINTS and (cpu.lo, cpu.hi) == (0.0, 100.0)
    assert temp.pts and temp.empty == "" and "max" in temp.mm
    assert HP.history_model(mk(power_last=5000.0), ROWS, OPT, T0).rows[0].level == 2


def test_missing_source_and_stale():
    m = HP.history_model(Store(clock=FakeClock(T0)), ROWS, OPT, T0)
    assert all(r.empty == "no source" and r.now_txt == "---" and r.level == -1 for r in m.rows)
    clock = FakeClock(T0)
    s = mk(clock)
    clock.advance(3600)
    s.tick()
    m = HP.history_model(s, ROWS, OPT, clock())
    assert all(r.now_txt == "---" and not r.live for r in m.rows)


def test_token_moves_once_a_minute_and_on_data():
    s = mk()
    a = HP.HistoryPixels(OPT, HP.history_model(s, ROWS, OPT, T0 - T0 % 60)).pixel_state(None, ENV, T0)
    b = HP.HistoryPixels(OPT, HP.history_model(s, ROWS, OPT, T0 - T0 % 60 + 30)).pixel_state(None, ENV, T0)
    assert a == b and hash(a) == hash(b)
    c = HP.HistoryPixels(OPT, HP.history_model(mk(power_last=10.0), ROWS, OPT, T0 - T0 % 60)).pixel_state(None, ENV, T0)
    assert a != c
    assert HP.HistoryPixels({**OPT, "pixels": "off"}, HP.history_model(s, ROWS, OPT, T0)).pixel_state(None, ENV, T0) is None


@pytest.mark.parametrize("size", [(8, 8), (40, 30), (320, 120), (400, 200), (1280, 600), (1920, 1080)])
def test_picture_every_size(size):
    for store in (mk(), Store(clock=FakeClock(T0))):
        img = historypic.draw(*size, HP.history_model(store, ROWS, OPT, T0), ENV)
        assert img.size == (max(8, size[0]), max(8, size[1])) and img.mode == "RGB"


def _page(extra=None) -> Store:
    s = mk()
    s.pages = {"p": {"grid": {"cols": 40, "rows": 12},
                     "boxes": [{"widget": "history", "at": [0, 0, 40, 12], "options": {**OPT, **(extra or {})}}]}}
    return s


def _render(s, pixels):
    return render_page(s, "p", 160, 45, LINUX_BLOCKS, 0, info(page_name="p", page_count=1, now=s.clock()),
                       pixels=ENV if pixels else None)


def test_page_integration():
    s = _page()
    assert check_pages(s.pages, {}, ()) == []
    g = _render(s, True)
    assert len(g.pixel_marks) == 1 and g.pixel_marks[0].token[0] == "history"
    m = g.pixel_marks[0]
    assert all(g.get(x, y)[0] == 32 for y in range(m.y, m.y + m.h) for x in range(m.x, m.x + m.w))
    img = m.widget.render_pixels(m.view, m.env, m.w * 10, m.h * 20, 1.0)
    assert img.size == (m.w * 10, m.h * 20)
    assert _render(s, False).pixel_marks == []                      # text displays, the mirror and /view
    assert _render(_page({"pixels": "off"}), True).pixel_marks == []
    assert check_pages(_page({"pixels": "sometimes"}).pages, {}, ())
