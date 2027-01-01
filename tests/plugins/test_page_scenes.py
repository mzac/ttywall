"""#796: ``Plugin.page_scenes`` and the example pictures of "Add a source" cover exactly the graphics scenes there are."""

from __future__ import annotations

from pathlib import Path

import pytest

from ttywall.config import CONFIG_SCHEMA
from ttywall.core.pagescenes import PAGE_SCENES, SCENE_INFO
from ttywall.plugins.base import PluginRegistry

STATIC = Path(__file__).resolve().parents[2] / "src" / "ttywall" / "web" / "static"
SCENES = set(CONFIG_SCHEMA["properties"]["pages"]["additionalProperties"]["properties"]["graphics"]["properties"]["scene"]["enum"])


def declared() -> dict[str, tuple[str, ...]]:
    reg = PluginRegistry()
    reg.load_builtins()
    return {n: reg.get(n).page_scenes for n in reg.names()}


def test_every_scene_is_named_by_a_plugin_and_described():
    named = {s for scenes in declared().values() for s in scenes}
    assert named == SCENES  # a new scene cannot be forgotten, and no plugin names one that does not exist
    assert set(SCENE_INFO) == SCENES and set(PAGE_SCENES) <= SCENES
    assert all(name and text and len(text) <= 100 for name, text in SCENE_INFO.values())


def test_a_source_page_scene_is_named_by_the_types_that_feed_it():
    d = declared()
    for scene in ("transit", "starlink", "satellites", "hfprop", "observatory"):
        assert d[scene] == (scene,)
    assert d["hazards"] == ("quakes",)
    assert d["adsb"] == ("radar",) and d["ntp"] == ("clock",)
    assert {n for n, s in d.items() if "energy" in s} == {"energy", "enphase", "fronius", "p1", "shelly_em", "solaredge", "victron"}
    assert {n for n, s in d.items() if "tonight" in s} == {"sky", "skycast"}  # the night and its forecast
    # the day picture takes the weather sources and stations (#827)
    assert {n for n, s in d.items() if "daypicture" in s} == {n for n, s in d.items() if "weather" in s}
    # the camera pages take the types with pictures
    reg = PluginRegistry()
    reg.load_builtins()
    assert {n for n, s in d.items() if "cameras" in s} == {n for n in reg.names() if reg.get(n).has_frames()}
    # the weather page takes the weather data contract; two generic types fill it only when an option says so
    assert {n for n, s in d.items() if "weather" in s} == (
        {n for n in reg.names() if "weather" in getattr(reg.get(n), "provides", ())} - {"mqtt_topic", "rtl433"})


def test_pictures():
    assert {p.name for p in STATIC.glob("preview-*.webp")} == {f"preview-{s}.webp" for s in SCENES}
    Image = pytest.importorskip("PIL.Image")
    for p in STATIC.glob("preview-*.webp"):
        assert p.stat().st_size <= 35_000, p.name
        with Image.open(p) as im:
            assert im.format == "WEBP" and im.size == (480, 270), p.name
