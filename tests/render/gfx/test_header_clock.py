"""The header clock of every full-screen page says AM or PM with 12 h (#930, style guide "Words, numbers, units,
time"), and the weather headers keep the rest of their line left of the wider clock."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import (seismo_data, makerspace_data, nowplaying_data, bikeshare_data, birds_data, energy_data, garden_data, gridmix_data, hfprop_data, icinga_data, observatory_data, launches_data, onthisday_data,  # noqa: E402
                              quakes_data, satellites_data, starlink_data, tides_data, tonight_data, transit_data,
                              prayer_data, rivers_data, weather_data)
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

PAGES = {"bikeshare": bikeshare_data, "transit": transit_data, "energy": energy_data, "starlink": starlink_data, "satellites": satellites_data,
         "hfprop": hfprop_data, "observatory": observatory_data, "tonight": tonight_data, "quakes": quakes_data,
         "icinga": icinga_data, "onthisday": onthisday_data, "tides": tides_data,
         "gridmix": gridmix_data, "rivers": rivers_data, "prayer": prayer_data, "garden": garden_data, "launches": launches_data, "birds": birds_data,
         "nowplaying": nowplaying_data, "makerspace": makerspace_data,
         "seismo": seismo_data}


def draw(monkeypatch, page: str, hour_format: str, **options) -> str:
    """The clock text in the header of one picture of ``page``."""
    seen: list[str] = []
    real = wx.C.clock_block
    monkeypatch.setattr(wx.C, "clock_block", lambda c, clock, *a, **k: (seen.append(clock), real(c, clock, *a, **k))[1])
    if page.startswith("weather"):
        scene = make_scene("weather", 960, 540, fmt="rgb565", style=page.split("-")[1], tz="UTC",
                           hour_format=hour_format, **options)
        scene.set_data(weather_data.full(storm=True), None)
        scene.render(weather_data.T)
    else:
        data = PAGES[page]
        scene = make_scene(page, 960, 540, fmt="rgb565", source="x", tz="UTC", hour_format=hour_format, **options)
        scene.set_data(data.view())
        scene.render(data.NOW)
    return seen[-1]


@pytest.mark.parametrize("page", [*PAGES, "weather-dashboard", "weather-pro"])
def test_am_pm_with_12h_only(monkeypatch, page):
    twelve = draw(monkeypatch, page, "12h")
    assert twelve.endswith((" AM", " PM")) and not twelve.startswith("0")
    assert draw(monkeypatch, page, "24h")[-1].isdigit()


@pytest.mark.parametrize("style", ["dashboard", "pro"])
@pytest.mark.parametrize("hours", ["24h", "12h"])
@pytest.mark.parametrize("title", ["Northfield", "Northfield Hill Observatory and Garden"])
def test_weather_header_stays_left_of_the_clock(monkeypatch, style, title, hours):
    """Title, live word, alarm pill, observation and condition: nothing on the header line passes the clock block."""
    ends: list[tuple[str, float]] = []
    edge: list[float] = []
    real_text, real_block = wx.C.text, wx.C.clock_block

    def text(c, x, y, s, size, fill, anchor="ls", bold=False):
        if not edge and y <= 72 and anchor[0] == "l":
            ends.append((s, x + c.tw(s, size, bold)))
        return real_text(c, x, y, s, size, fill, anchor=anchor, bold=bold)

    def block(c, *a, **k):
        edge.append(real_block(c, *a, **k))
        return edge[-1]

    monkeypatch.setattr(wx.C, "text", text)
    monkeypatch.setattr(wx.C, "clock_block", block)
    scene = make_scene("weather", 1280, 720, fmt="rgb565", style=style, title=title, tz="UTC", hour_format=hours)
    scene.set_data(weather_data.full(storm=True), None)
    scene.render(weather_data.T)
    assert ends and edge
    assert not [(s, end) for s, end in ends if end > edge[0]]
