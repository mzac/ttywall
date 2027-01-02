"""The cheap checks of docs/design/style-guide.md (#904): text not under the smallest size, colours from the kit, the
guide's colour table equal to the code, and the sample page showing every part of ``pagekit``.

The two lists of exceptions below are the differences the guide's audit names. Make them shorter, never longer: a new
page meets both rules."""
from __future__ import annotations

import ast
import importlib.util
import inspect
import re
from pathlib import Path

import pytest

from ttywall.core.pagescenes import SCENE_INFO
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.render import gfx
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

from tests.render.gfx import (news_data, daypicture_data, seismo_data, makerspace_data, wordwall_data, nowplaying_data, bikeshare_data, household_data, birds_data, counter_data, energy_data, garden_data, gridmix_data, hfprop_data, icinga_data, museum_data, observatory_data, launches_data, onthisday_data, picture_data, prayer_data, quakes_data, rivers_data, rooms_data,
                              satellites_data, schoolday_data, scoreboard_data, ships_data, starlink_data,
                              tides_data, tonight_data, transit_data, weather_data)

ROOT = Path(__file__).resolve().parents[3]
GFX = ROOT / "src" / "ttywall" / "render" / "gfx"
GUIDE = ROOT / "docs" / "design" / "style-guide.md"

MIN_TEXT = 13            # reference units: pixels on a 1920 x 1080 screen
# page -> the smallest size it uses today (floor of it), when that is under MIN_TEXT
SMALL_TEXT = {"starlink": 12, "satellites": 12, "observatory": 11, "tonight": 11, "weather": 12, "weather-pro": 10}
# looks of their own (guide, "Pages with their own look"): their sizes are not measured here
OWN_LOOKS = {"radar", "cameras", "clock", "photos"}
DATA = {"transit": transit_data, "energy": energy_data, "starlink": starlink_data, "satellites": satellites_data,
        "hfprop": hfprop_data, "observatory": observatory_data, "tonight": tonight_data, "quakes": quakes_data, "icinga": icinga_data,
        "onthisday": onthisday_data, "tides": tides_data, "rooms": rooms_data, "ships": ships_data, "gridmix": gridmix_data,
        "scoreboard": scoreboard_data, "counter": counter_data, "rivers": rivers_data, "prayer": prayer_data, "garden": garden_data,
        "schoolday": schoolday_data, "picture": picture_data, "bikeshare": bikeshare_data, "launches": launches_data, "birds": birds_data, "museum": museum_data, "household": household_data,
        "nowplaying": nowplaying_data, "makerspace": makerspace_data, "wordwall": wordwall_data,
        "seismo": seismo_data, "daypicture": daypicture_data, "news": news_data}
PAGES = [*DATA, "weather", "weather-pro"]

# the modules that draw full pages (not the kit itself: wxcanvas, pagekit, and wx for the weather boxes)
PAGE_MODULES = ("news", "daypicture", "seismo", "makerspace", "wordwall", "nowplaying", "household", "birds", "launches", "bikeshare", "museum", "picture", "schoolday", "garden", "counter", "prayer", "rivers", "gridmix", "scoreboard", "icinga", "ships", "shipsmap", "rooms", "resourcerows", "onthisday", "tides", "transit", "energy", "starlink", "satellites", "hfprop", "observatory", "tonight", "quakes",
                "skycast", "spacebox", "duedates", "roomsbox", "worldmap", "weather", "weatherdata", "weatherpro", "wxdash", "wxpro", "wxextra")
# the kit, the plumbing, and what has a look of its own or is a box: a new module goes in one of the two lists
OTHER_MODULES = {"__init__", "cameras", "camview", "clockface", "differ", "encoder", "games", "geo", "graphpic",
                 "historypic", "layer", "looks", "map", "osmmap", "pagekit", "palette", "photos", "qrpic", "radar",
                 "scene", "status", "studioclock", "truecolour", "userfonts", "wx", "wxcanvas"}
# module -> the colours written out in it that the kit does not have
OWN_COLOURS = {
    # the approved day picture mockup (#827): the light of the sky, cloud, snow and stars (none is a state colour)
    "daypicture": "#2c3444 #2c347a #32384c #3c465a #54a0f6 #6048a8 #7cc4fa #8892a4 #bec6dc #e2708a #e2e8f4 #ffb468",
    # the approved Household mockup (#825): bin colours (identities, not states), a person's pink and the plate
    "household": "#000000 #408cec #464e5c #4e5666 #56b068 #808896 #9470dc #966846 #969eac #b0b8c8 #ced4e0 #f08cbe #ffffff",
    # the approved Makerspace mockup (#823): the green of the open sign and its edge
    "makerspace": "#14462e #78e896",
    # the approved Now playing mockup (#824): three more identity colours for artists (none is a state colour)
    "nowplaying": "#6e96ff #d6c8a0 #f48fb1",
    # the approved Seismograph mockup (#826): the paper, its grid and the lines of odd hours (none is a state)
    "seismo": "#0f131b #181e29 #222a38 #80b2e2",
    # the approved Museum frame mockup (#816): the warm wall, the gilded frame, its liner and shadow (none is a state)
    "museum": "#07080a #0d0e11 #181410 #544022 #8a6e3e #bc9e62",
    # the approved Field and garden mockup (#817): sky, grass and plants, the soil by its moisture, the temperature line
    "garden": ("#000000 #182234 #303e60 #424454 #4a7846 #588c50 #604e42 #70a462 #806244 #a48054 #d6c8b0 #deb276 "
               "#e2d6be #ff8a6c"),
    # the approved Prayer times mockup (#814): night, twilight and daylight of the ring of the day (none is a state)
    "prayer": "#181f30 #384c78 #5476a4",
    # the approved River levels mockup (#810): the tide page's blues, the staff gauge board, its post and the bed
    "rivers": "#000204 #124068 #161a22 #185686 #1e2532 #2e2a28 #383e4c #68ccff #e4e2d6",
    # the approved Grid now mockup (#809): one identity colour per kind of generation and the lane's dark end
    "gridmix": ("#3a7cd6 #5c949c #646e82 #68b2a0 #6c86a8 #705c54 #545260 #7a8064 #7e7684 #8ca868 #9674c4 "
                "#b2846c #1e2c34"),
    "transit": "#171d28 #1a202b",
    # the approved ship class colours and the sea, land, coast and quay of the chart (#789; none is a state colour)
    "ships": ("#60a0ff #6ece7c #9ca6b6 #b896ff #e2a47a #f07ca0 #f0da5c"),
    "shipsmap": ("#0c1524 #1c283c #303948 #3a4e6c #424c5e #68768e #707e96"),
    "energy": "#1a202b #343e50 #3a4458 #70684e #e2e7f0",
    "starlink": "#424b5e #4e586c #788498 #ecc86e",
    "satellites": "#0c1016 #161c26 #1e344c #242c3b #2c3546 #4c8c08 #566176 #5c80a0 #606c84 #68748c #8490a6",
    "hfprop": "#569678 #96be60 #b050d2 #d4386e #d6c450 #e26258 #e84c3c #ecce46 #f07832 #f0a03c",
    "observatory": "#0d1119 #121924 #181e29 #262f40 #2c3546 #2c384e #465268 #56627a #5c687e #96a0b4 #f096c8",
    "tonight": ("#090c12 #0a180e #131927 #161c26 #1b212d #1b2335 #242e44 #262f40 #2e3a52 #321e18 #3a80ba "
                "#3e4658 #4e581e #606c82 #687284 #788498 #96a2b8 #96d7ff #b2de6e #c8cedc #f096c8 #ffce6e"),
    "quakes": "#171e2a",
    # the approved resource rows of #811: identity blue of "on now" and its shades (none is a state colour)
    "resourcerows": "#0e121a #161c26 #181e29 #1b4270 #1c283c #2668b0",
    # the approved seascape of #786: sky, water, sand and tide colours of its own (none is a state colour)
    "tides": "#060c12 #0b0e15 #10263c #124068 #131b2a #14304a #185686 #19202c #1b273c #60523a #68ccff #e2d6b4",
    "skycast": "#181f18",
    "worldmap": ("#07090f #0b0e15 #11161f #171e2a #181d28 #191f2a #212937 #283c5c #2c2c2c #2c3748 #322846 "
                 "#383838 #3c3c3c #484848 #4e5c74 #546c90 #564870 #646464 #6c7e9c #6e6e6e #8470b0 #e4ba6e"),
    "weatherpro": "#010205 #5aa0eb",
    "wxdash": ("#000000 #008afa #0e121a #10141c #1e0808 #343c4e #3a4356 #3c4558 #3e485c #464e62 "
               "#465064 #4e586c #5a647a #5c667a #96aac8 #ffffff"),
    "wxpro": ("#0e121a #0f131b #180806 #1e2532 #2c3444 #344056 #424b5e #4e586c #5a6478 #78849c #82c8ff "
              "#eceef2"),
    "wxextra": "#19324b #283460 #962850 #96a2b8 #96aadc #ba54c8 #d6e2f4 #e8d048 #ff9a3c",
}


def recorded(monkeypatch) -> list[float]:
    """Every size of text drawn on the kit's canvas from now on."""
    sizes: list[float] = []

    def wrap(fn):
        def inner(self, x, y, s, size, *a, **kw):
            if s != "?":            # the "?" inside the unknown mark is part of the shape, not text to read
                sizes.append(size)
            return fn(self, x, y, s, size, *a, **kw)
        return inner

    for name in ("text", "mono", "halo_text"):
        monkeypatch.setattr(wx.C, name, wrap(getattr(wx.C, name)))
    return sizes


def draw_states(page: str) -> None:
    """The page with its full data, with a source that failed and with no source at all."""
    if page.startswith("weather"):
        style = "pro" if page.endswith("pro") else "dashboard"
        for data in (weather_data.full(), None):
            sc = gfx.make_scene("weather", 1920, 1080, fmt="xrgb8888", style=style, title="Northfield", tz="UTC")
            sc.set_data(data, None)
            sc.render(weather_data.T)
        return
    data = DATA[page]
    failed = SourceView(page, (), {}, SourceStatus(state=SourceState.FAILED), data.NOW, "UTC")
    for view in (data.view(full=True) if page == "observatory" else data.view(), failed, None):
        extra, companions = {}, None
        if page == "household":
            extra = {"weather": "wx", "transit": "bus"}
        if page == "tonight":
            companions = {"conditions": data.cond_view(), "satellites": data.sats_view(), "space": data.space_view()}
            extra = {"pinned": data.PINNED, **{k: k for k in companions}}
        sc = gfx.make_scene(page, 1920, 1080, fmt="xrgb8888", source=page, **extra)
        sc.set_data(view)
        if companions:
            sc.set_companions(companions)
        if page == "daypicture" and view is not None:
            sc.set_record(data.record())
            sc.set_home(data.HOME)
        if page == "household":
            sc.set_companions({"weather": data.weather(), "transit": data.transit()})
        if page in ("picture", "museum"):
            sc.set_pictures(data.pictures() if view is not None else None)
        sc.render(data.NOW)


def test_every_page_is_checked_or_has_a_look_of_its_own():
    assert set(PAGES) - {"weather-pro"} == set(SCENE_INFO) - OWN_LOOKS


@pytest.mark.parametrize("page", PAGES)
def test_smallest_text(page, monkeypatch):
    sizes = recorded(monkeypatch)
    draw_states(page)
    smallest = min(sizes)
    floor = SMALL_TEXT.get(page, MIN_TEXT)
    assert smallest >= floor, f"{page}: text of size {smallest:g}, the smallest allowed is {floor}"
    if page in SMALL_TEXT:
        assert smallest < floor + 1, f"{page}: the smallest text is now {smallest:g}: update SMALL_TEXT"


def test_every_module_is_checked_or_named():
    modules = {p.stem for p in GFX.glob("*.py")}
    assert modules == set(PAGE_MODULES) | OTHER_MODULES, "a full page goes in PAGE_MODULES, anything else in OTHER_MODULES"


def kit_colours() -> set[tuple[int, int, int]]:
    from ttywall.render.gfx import wx as boxkit

    out: set = set()

    def walk(v) -> None:
        if isinstance(v, (tuple, list)):
            if len(v) == 3 and all(type(i) is int for i in v):
                out.add(tuple(v))
            else:
                for i in v:
                    walk(i)
        elif isinstance(v, dict):
            walk(list(v.values()))

    for mod in (wx, P, boxkit):
        for name, value in vars(mod).items():
            if name.isupper():
                walk(value)
    return out


def literal_colours(module: str) -> set[str]:
    kit = kit_colours()
    found = set()
    for node in ast.walk(ast.parse((GFX / f"{module}.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Tuple) and len(node.elts) == 3 and all(
                isinstance(e, ast.Constant) and type(e.value) is int and 0 <= e.value <= 255 for e in node.elts):
            rgb = tuple(e.value for e in node.elts)  # type: ignore[attr-defined]
            if rgb not in kit:
                found.add("#%02x%02x%02x" % rgb)
    return found


@pytest.mark.parametrize("module", PAGE_MODULES)
def test_colours_come_from_the_kit(module):
    found, known = literal_colours(module), set(OWN_COLOURS.get(module, "").split())
    assert not found - known, f"{module}.py: take these colours from the kit (wxcanvas, pagekit): {sorted(found - known)}"
    assert not known - found, f"{module}.py: no longer used, remove from OWN_COLOURS: {sorted(known - found)}"


def test_guide_colour_table_matches_the_code():
    sample = _sample(ROOT / "scripts" / "style_sample.py")
    table = dict(re.findall(r"\| `(\w+)` \| `(#[0-9a-f]{6})` \|", GUIDE.read_text(encoding="utf-8")))
    want = {name: "#%02x%02x%02x" % col for group in (sample.SURFACES, sample.TEXT_LEVELS, sample.STATUS, sample.DATA)
            for name, col in group}
    assert table == want


def _sample(path: Path):
    spec = importlib.util.spec_from_file_location("style_sample", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sample_page_shows_every_part_of_the_kit(monkeypatch):
    called: set[str] = set()
    parts = [n for n, f in vars(P).items() if inspect.isfunction(f) and f.__module__ == P.__name__
             and not n.startswith("_")]

    def spy(name, fn):
        def inner(*a, **kw):
            called.add(name)
            return fn(*a, **kw)
        return inner

    for name in parts:
        monkeypatch.setattr(P, name, spy(name, getattr(P, name)))
    sizes = recorded(monkeypatch)
    img = _sample(ROOT / "scripts" / "style_sample.py").picture()
    assert img.size == (1920, 1080)
    assert not set(parts) - called, "add these parts of pagekit to scripts/style_sample.py"
    assert min(sizes) >= MIN_TEXT
