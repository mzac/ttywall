"""The text version of a weather scene page without boxes (#599): what text displays, the web mirror and ``/view`` show for a
page with ``graphics: {scene: weather}`` and no ``boxes``: the place, the condition and the main numbers of the page's source
as lines. A page with boxes shows its boxes instead (the usual text widgets). Pure text, never an error."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import weatheropts
from ttywall.plugins import _weather as wx
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas
from ttywall.render.gfx.weatherdata import Metric, condition_of, num  # pure helpers: Pillow is not needed here


def lines_of(facts: Mapping[str, Any], title: str) -> list[tuple[str, int]]:
    m = Metric(facts)
    cond = condition_of(facts)[0]

    def v(x: float | None, fmt: str, unit: str) -> str:
        return "---" if x is None else format(x, fmt) + unit

    out = [(title, W.C_WHITE), (cond, W.C_CYAN)] if cond else [(title, W.C_WHITE)]
    out.append((f"Temperature  {v(m.temp('temperature'), '.1f', ' °C')}   feels {v(m.temp('feels_like'), '.1f', ' °C')}", W.C_WHITE))
    wind, gust = m.wind("wind"), m.wind("wind_gust")
    d = num(facts.get("wind_dir"))
    out.append((f"Wind  {v(wind, '.0f', ' km/h')}   gust {v(gust, '.0f', '')}   from {'---' if d is None else f'{d:03.0f}°'}", W.C_WHITE))
    out.append((f"Pressure  {v(m.press('pressure'), '.1f', ' hPa')}   humidity {v(num(facts.get('humidity')), '.0f', ' %')}", W.C_WHITE))
    out.append((f"Rain today  {v(m.rain('rain_today'), '.1f', ' mm')}   UV {v(num(facts.get('uv')), '.0f', '')}", W.C_WHITE))
    return out


def draw_weather_text(store: Any, area: Canvas, graphics: Mapping[str, Any], default_tz: str, page_name: str = "") -> None:
    try:
        o = weatheropts.normalise(graphics, default_tz)
    except ValueError:
        area.text_ellipsis(0, 0, f"page {page_name!r}: bad weather options", area.w, W.C_RED)
        return
    if o["source"] not in store.source_ids():
        area.text_ellipsis(0, 0, f"weather source {o['source']!r} not found", area.w, W.C_RED)
        return
    facts = dict(store.view(o["source"]).facts)
    if o["fallback"]:   # #587: fields the source lacks from the fallback sources
        ids = store.source_ids()
        facts = wx.merge(facts, *(store.view(i).facts for i in o["fallback"] if i in ids))
    rows = lines_of(facts, o["title"] or "Weather")
    for i, (text, fg) in enumerate(rows[:area.h]):
        area.text_ellipsis(0, i, text, area.w, fg)
