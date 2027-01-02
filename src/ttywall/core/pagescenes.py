"""Full-screen source pages (#742-#746): graphics scenes that show one source, ``graphics: {scene: <name>, source: ...}``.
One entry per scene, used by the configuration check, the viewers and the text version, so a new page adds an entry,
its options module (``normalise(graphics, default_tz, where)``) and its scene (``render/gfx``). Pure Python."""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class PageScene:
    options: str                                    # module with ``normalise``
    # the text version of a page without boxes: the source's own widgets as ``(widget, x, y, w, h)`` on a 12x12 grid
    text_boxes: tuple[tuple[str, int, int, int, int], ...]
    # options that name further sources the page shows when they are given (#800); a scene with companions gets their
    # views with ``set_companions``, and its options module may give ``text_boxes(options)`` itself
    companions: tuple[str, ...] = ()


PAGE_SCENES: dict[str, PageScene] = {
    "seismo": PageScene("ttywall.core.seismoopts", (("trace", 0, 0, 12, 8), ("activity", 0, 8, 12, 4)),
                        ("hazards",)),
    "makerspace": PageScene("ttywall.core.makerspaceopts", (), ("calendar", "printer")),
    "quakes": PageScene("ttywall.core.quakeopts", (("region", 0, 0, 12, 12),)),
    "picture": PageScene("ttywall.core.pictureopts", (("info", 0, 0, 12, 12),)),
    "museum": PageScene("ttywall.core.museumopts", (("label", 0, 0, 12, 12),)),
    "photos": PageScene("ttywall.core.photoopts", (), ("weather",)),   # its text version is one line: render/phototext.py
    "starlink": PageScene("ttywall.core.starlinkopts",
                          (("status", 0, 0, 12, 7), ("outages", 0, 7, 8, 5), ("problems", 8, 7, 4, 5))),
    "satellites": PageScene("ttywall.core.satopts", (("sky", 0, 0, 5, 12), ("passes", 5, 0, 7, 7),
                                                     ("tiles", 5, 7, 7, 5))),
    "hfprop": PageScene("ttywall.core.hfpropopts", (("bands", 0, 0, 12, 6), ("solar", 0, 6, 8, 6),
                                                   ("problems", 8, 6, 4, 6))),
    "transit": PageScene("ttywall.core.transitopts", (("board", 0, 0, 12, 9), ("alerts", 0, 9, 12, 3))),
    "observatory": PageScene("ttywall.core.obsopts", (), ("sky",)),
    "nowplaying": PageScene("ttywall.core.nowplayingopts",
                            (("now", 0, 0, 12, 6), ("queue", 0, 6, 6, 6), ("history", 6, 6, 6, 6))),
    "birds": PageScene("ttywall.core.birdsopts", (("latest", 0, 0, 5, 5), ("today", 5, 0, 7, 5), ("chorus", 0, 5, 12, 7))),
    "launches": PageScene("ttywall.core.launchesopts", (("next", 0, 0, 12, 7), ("list", 0, 7, 12, 5))),
    "onthisday": PageScene("ttywall.core.onthisdayopts", (("one", 0, 0, 12, 5), ("today", 0, 5, 12, 7))),
    "bikeshare": PageScene("ttywall.core.bikeshareopts", (("stations", 0, 0, 12, 12),)),
    "prayer": PageScene("ttywall.core.prayeropts", (("today", 0, 0, 7, 12), ("next", 7, 0, 5, 12))),
    "scoreboard": PageScene("ttywall.core.scoreboardopts", (("score", 0, 0, 12, 12),)),
    "counter": PageScene("ttywall.core.counteropts", (("numbers", 0, 0, 12, 7), ("specials", 0, 7, 12, 5))),
    "tonight": PageScene("ttywall.core.tonightopts", (), ("conditions", "satellites", "space")),
    "icinga": PageScene("ttywall.core.icingaopts", (("status", 0, 0, 12, 8), ("summary", 0, 8, 12, 4))),
    "news": PageScene("ttywall.core.newsopts", (("feature", 0, 0, 12, 6), ("headlines", 0, 6, 12, 6))),
    "rooms": PageScene("ttywall.core.roomsopts", (("rooms", 0, 0, 12, 12),)),
    "garden": PageScene("ttywall.core.gardenopts", (("today", 0, 0, 12, 5), ("week", 0, 5, 6, 7),
                                                   ("windows", 6, 5, 6, 7))),
    "schoolday": PageScene("ttywall.core.schooldayopts", (("now", 0, 0, 7, 12), ("day", 7, 0, 5, 12))),
    "rivers": PageScene("ttywall.core.riversopts", (("levels", 0, 0, 12, 5), ("gauge", 0, 5, 12, 7))),
    "gridmix": PageScene("ttywall.core.gridmixopts", (("now", 0, 0, 6, 8), ("share", 6, 0, 6, 8), ("day", 0, 8, 12, 4))),
    "tides": PageScene("ttywall.core.tidesopts", (), ("marine", "weather")),
    "ships": PageScene("ttywall.core.shipsopts", (("list", 0, 0, 8, 12), ("stats", 8, 0, 4, 6), ("movements", 8, 6, 4, 6))),
    "energy": PageScene("ttywall.core.energyopts", (("flow", 0, 0, 12, 6), ("today", 0, 6, 12, 3), ("power", 0, 9, 12, 3))),
    "wordwall": PageScene("ttywall.core.wordwallopts", (("card", 0, 0, 12, 12),)),
    "household": PageScene("ttywall.core.householdopts", (("bins", 0, 0, 4, 7), ("dinner", 4, 0, 4, 7),
                                                         ("turns", 8, 0, 4, 7), ("events", 0, 7, 12, 5)),
                           ("weather", "transit")),
    "daypicture": PageScene("ttywall.core.daypictureopts", ()),   # #827: recorded by core/daylog.py
}


# Every full-screen scene of ``graphics.scene`` (the ones above and radar, cameras, weather, clock): scene -> (page
# name, one line). The source picker shows them with the picture ``web/static/preview-<scene>.webp``, made by
# ``scripts/gfx-screenshots.py``; a plugin names its scenes in ``Plugin.page_scenes`` (#796).
SCENE_INFO: dict[str, tuple[str, str]] = {
    "seismo": ("Seismograph", "The ground under the building as a paper drum, from a Raspberry Shake."),
    "makerspace": ("Makerspace", "The open sign, which machines are free and what is coming up."),
    "radar": ("Radar", "Aircraft on a radar scope with a flight list."),
    "photos": ("Photos", "Photos of a source, one at a time, full screen."),
    "picture": ("Picture", "One large picture such as the Earth from space, with its time and age."),
    "museum": ("Museum", "A public-domain painting in a frame, with its title and artist."),
    "cameras": ("Cameras", "Camera pictures in a grid, one large or your own layout."),
    "weather": ("Weather", "Current conditions, history graphs and the forecast."),
    "clock": ("Studio clock", "A large clock with a seconds ring and status lamps such as NTP lock."),
    "icinga": ("Icinga", "Problems folded into causes, what is handled, the last hours and Icinga's own health."),
    "news": ("News", "The headlines of your feeds: one story large, the next ones beside it and the last 12 hours."),
    "rooms": ("Rooms", "Now and next by room, with a time bar of the next hours."),
    "schoolday": ("School day", "The period now, the minutes to the bell and today's bells, from your timetable."),
    "scoreboard": ("Scoreboard", "Two teams, a score read across the hall and the match clock, operated in the room."),
    "counter": ("Counter board", "Order numbers preparing and ready, today's specials and the opening hours."),
    "tides": ("Tide and surf", "Tide now and next, the curve, swell and wind at the beach, sun, moon and the week."),
    "garden": ("Field and garden", "Frost tonight, the soil under your feet, water balance, dry hours and degree days."),
    "rivers": ("River levels", "Your river on a staff gauge: level, rising or falling, and the last days."),
    "transit": ("Departure board", "The next departures of your stops, with delays and alerts."),
    "gridmix": ("Grid now", "How the region's electricity is made today and tomorrow, and the greenest hours."),
    "energy": ("Energy", "Power flowing between solar, battery, grid and home, with today's curves."),
    "quakes": ("Earthquake map", "Recent earthquakes on a map of the region you choose."),
    "ships": ("Ships", "A harbour chart from an AIS source, the closest vessel, arrivals and departures."),
    "starlink": ("Starlink", "The dish's link, latency, obstructions and outages."),
    "satellites": ("Satellites", "A sky plot, a world map and the next passes."),
    "hfprop": ("HF propagation", "Band conditions by day and night, and the solar numbers."),
    "observatory": ("Observatory", "Where the telescope points, guiding and the equipment."),
    "nowplaying": ("Now playing", "The title large with its artist, the progress, what comes next and the last hour."),
    "birds": ("Birds heard today", "The birds your BirdNET-Go heard: the latest, the day as a band of colour and species by hour."),
    "launches": ("Rocket launches", "The countdown to the next rocket launch, the ones after it and a map of the sites."),
    "onthisday": ("On this day", "What happened on today's date, one event large and the others around it."),
    "bikeshare": ("Bike share", "Bikes and free docks at your stations, nearest first."),
    "prayer": ("Prayer times", "Today's prayer times and the countdown to the next one."),
    "tonight": ("Tonight", "When it is dark, the forecast hour by hour and the targets that are well placed."),
    "wordwall": ("Word wall", "One word of your own list at a time, large, with what it means and a sentence."),
    "household": ("Household board", "Tonight's bin, dinner, whose turn it is, what is coming up and when to leave."),
    "daypicture": ("The day as a picture", "A ring the wall paints from its own data, one stroke every five minutes."),
}


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    """The options of the page's scene, defaults filled in (hashable values; ``source`` is the source id).
    ``ValueError`` with the option's path on a bad value."""
    mod = importlib.import_module(PAGE_SCENES[str(g.get("scene"))].options)
    return mod.normalise(g, default_tz, where)


def sources_of(g: Mapping[str, Any]) -> set[str]:
    """Every source a source page names: its ``source``, its companions and the sources of its machine rows."""
    entry = PAGE_SCENES.get(str(g.get("scene")))
    keys = ("source", *(entry.companions if entry else ()))
    values = [g.get(k) for k in keys]
    if entry and isinstance(g.get("machines"), (list, tuple)):       # the makerspace page (#823)
        values += [r.get("source") for r in g["machines"] if isinstance(r, Mapping)]
    out = {v.strip() for v in values if isinstance(v, str) and v.strip()}
    inputs = g.get("inputs")
    if isinstance(inputs, Mapping):           # #827: "<source>.<fact>" per role
        out |= {v.partition(".")[0] for v in inputs.values() if isinstance(v, str) and "." in v}
    return out


def text_boxes(g: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The boxes that stand in for the picture on text displays ([] when the options are bad or name no source).
    The widgets get the page's own narrowing options (the module's ``widget_options``)."""
    try:
        o = normalise(g)
    except (ValueError, KeyError):
        return []
    entry = PAGE_SCENES[str(g.get("scene"))]
    mod = importlib.import_module(entry.options)
    if hasattr(mod, "text_boxes"):
        return [{"widget": f"{sid}.{w}" if sid else w, "at": [x, y, cw, ch], "options": opts}
                for sid, w, x, y, cw, ch, opts in mod.text_boxes(o)]
    return [{"widget": f"{o['source']}.{w}", "at": [x, y, cw, ch], "options": mod.widget_options(w, o)}
            for w, x, y, cw, ch in entry.text_boxes]
