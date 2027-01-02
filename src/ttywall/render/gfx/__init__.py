"""Graphics pages (D26): pictures drawn on the server with Pillow and streamed as changed rectangles. Pillow is
imported lazily: without it the server runs text-only (``available()`` is False and nothing here is imported)."""
from __future__ import annotations

from typing import Any


def available() -> bool:
    try:
        import PIL.Image  # noqa: F401
        import PIL.ImageFont  # noqa: F401
        from PIL import features
        return bool(features.check("freetype2"))
    except Exception:
        return False


def make_scene(name: str, w: int, h: int, **options: Any):
    """The built-in scene ``name`` ("radar", "cameras", "layer", "clock", "weather", "transit", "energy", "starlink", "satellites", "hfprop", "observatory", "tonight", "quakes", "photos", "icinga", "onthisday", "tides", "ships", "rooms", "gridmix", "scoreboard", "rivers", "prayer", "counter", "garden", "schoolday", "picture", "bikeshare", "launches", "museum", "birds", "household", "nowplaying", "makerspace", "wordwall", "seismo", "daypicture", "news") for a picture of w x h pixels. Raises RuntimeError without Pillow."""
    if not available():
        raise RuntimeError("graphics pages need Pillow")
    if name == "radar":
        from ttywall.render.gfx.radar import RadarScene
        return RadarScene(w, h, **options)
    if name == "cameras":
        from ttywall.render.gfx.cameras import CameraScene
        return CameraScene(w, h, **options)
    if name == "layer":
        from ttywall.render.gfx.layer import LayerScene
        return LayerScene(w, h, **options)
    if name == "clock":
        from ttywall.render.gfx.studioclock import ClockScene
        return ClockScene(w, h, **options)
    if name == "weather":
        from ttywall.render.gfx.weather import WeatherScene
        return WeatherScene(w, h, **options)
    if name == "counter":
        from ttywall.render.gfx.counter import CounterScene
        return CounterScene(w, h, **options)
    if name == "scoreboard":
        from ttywall.render.gfx.scoreboard import ScoreboardScene
        return ScoreboardScene(w, h, **options)
    if name == "daypicture":
        from ttywall.render.gfx.daypicture import DayPictureScene

        return DayPictureScene(w, h, **options)
    if name == "household":
        from ttywall.render.gfx.household import HouseholdScene
        return HouseholdScene(w, h, **options)
    if name == "makerspace":
        from ttywall.render.gfx.makerspace import MakerspaceScene

        return MakerspaceScene(w, h, **options)
    if name == "schoolday":
        from ttywall.render.gfx.schoolday import SchoolDayScene
        return SchoolDayScene(w, h, **options)
    if name == "wordwall":
        from ttywall.render.gfx.wordwall import WordWallScene
        return WordWallScene(w, h, **options)
    if name == "news":
        from ttywall.render.gfx.news import NewsScene

        return NewsScene(w, h, **options)
    if name == "rooms":
        from ttywall.render.gfx.rooms import RoomsScene
        return RoomsScene(w, h, **options)
    if name == "tides":
        from ttywall.render.gfx.tides import TidesScene
        return TidesScene(w, h, **options)
    if name == "ships":
        from ttywall.render.gfx.ships import ShipsScene
        return ShipsScene(w, h, **options)
    if name == "garden":
        from ttywall.render.gfx.garden import GardenScene
        return GardenScene(w, h, **options)
    if name == "rivers":
        from ttywall.render.gfx.rivers import RiversScene
        return RiversScene(w, h, **options)
    if name == "gridmix":
        from ttywall.render.gfx.gridmix import GridMixScene
        return GridMixScene(w, h, **options)
    if name == "transit":
        from ttywall.render.gfx.transit import TransitScene
        return TransitScene(w, h, **options)
    if name == "tonight":
        from ttywall.render.gfx.tonight import TonightScene
        return TonightScene(w, h, **options)
    if name == "observatory":
        from ttywall.render.gfx.observatory import ObservatoryScene
        return ObservatoryScene(w, h, **options)
    if name == "energy":
        from ttywall.render.gfx.energy import EnergyScene
        return EnergyScene(w, h, **options)
    if name == "starlink":
        from ttywall.render.gfx.starlink import StarlinkScene
        return StarlinkScene(w, h, **options)
    if name == "satellites":
        from ttywall.render.gfx.satellites import SatellitesScene
        return SatellitesScene(w, h, **options)
    if name == "hfprop":
        from ttywall.render.gfx.hfprop import HfPropScene
        return HfPropScene(w, h, **options)
    if name == "icinga":
        from ttywall.render.gfx.icinga import IcingaScene
        return IcingaScene(w, h, **options)
    if name == "onthisday":
        from ttywall.render.gfx.onthisday import OnThisDayScene
        return OnThisDayScene(w, h, **options)
    if name == "launches":
        from ttywall.render.gfx.launches import LaunchesScene
        return LaunchesScene(w, h, **options)
    if name == "seismo":
        from ttywall.render.gfx.seismo import SeismoScene

        return SeismoScene(w, h, **options)
    if name == "nowplaying":
        from ttywall.render.gfx.nowplaying import NowPlayingScene
        return NowPlayingScene(w, h, **options)
    if name == "birds":
        from ttywall.render.gfx.birds import BirdsScene
        return BirdsScene(w, h, **options)
    if name == "prayer":
        from ttywall.render.gfx.prayer import PrayerScene
        return PrayerScene(w, h, **options)
    if name == "picture":
        from ttywall.render.gfx.picture import PictureScene
        return PictureScene(w, h, **options)
    if name == "bikeshare":
        from ttywall.render.gfx.bikeshare import BikeshareScene
        return BikeshareScene(w, h, **options)
    if name == "museum":
        from ttywall.render.gfx.museum import MuseumScene
        return MuseumScene(w, h, **options)
    if name == "photos":
        from ttywall.render.gfx.photos import PhotosScene
        return PhotosScene(w, h, **options)
    if name == "quakes":
        from ttywall.render.gfx.quakes import QuakesScene
        return QuakesScene(w, h, **options)
    raise ValueError(f"unknown graphics scene {name!r}")
