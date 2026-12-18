"""Issue #153: the page's map options reach the scene; the receiver position travels outside the options and facts."""
from __future__ import annotations

import io
import json
import zipfile

import pytest

pytest.importorskip("PIL")

from tests.transport.test_gfx_pages import Rig, rig_factory  # noqa: E402,F401
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.plugins import _adsb  # noqa: E402
from ttywall.settings import backup  # noqa: E402

EGLL = (51.4706, -0.4619)


def cfg(g, data_dir=None):
    return build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"radar": {"boxes": [], "graphics": {"scene": "radar", "source": "sky", "look": "phosphor", **g}}},
        "displays": {"d1": {"pages": ["radar"], "mode": "graphics"}},
    }, data_dir=data_dir)


def test_schema_accepts_and_rejects_map_options():
    cfg({"map": "vector", "map_style": "color", "map_airports": False, "map_brightness": 0.4})
    cfg({"map": "tiles", "map_tiles": "https://tiles.example.net/{z}/{x}/{y}.png", "map_attribution": "Example"})
    for bad in ({"map": "satellite"}, {"map_style": "neon"}, {"map_brightness": 2}, {"map": "tiles", "map_tiles": "https://x/t.png"},
                {"map_tiles": "ftp://x/{z}/{x}/{y}"}, {"map_lat": 1.0}):
        with pytest.raises(ConfigError):
            cfg(bad)


def test_options_reach_the_scene_and_the_centre_does_too_but_not_through_options(rig_factory, tmp_path):  # noqa: F811
    r = rig_factory(cfg({"map": "tiles", "map_tiles": "https://tiles.example.net/{z}/{x}/{y}.png",
                         "map_brightness": 0.3}, data_dir=str(tmp_path)))
    _adsb.remember_home("sky", EGLL)
    try:
        r.go("radar")
        sc = r.pumps[0].scene
        assert (sc.map_mode, sc.map_brightness, sc.map_tiles) == ("tiles", 0.3, "https://tiles.example.net/{z}/{x}/{y}.png")
        assert sc.tile_cache == str(tmp_path / "cache" / "tiles")
        assert sc._home == EGLL
        spec = r.reg.graphics_spec(r.v)
        dumped = json.dumps(spec[1], default=str)
        assert "51.47" not in dumped and "0.46" not in dumped and "lat" not in dumped
    finally:
        _adsb.remember_home("sky", None)


def test_default_page_has_no_map(rig_factory):  # noqa: F811
    r = rig_factory(cfg({}))
    r.go("radar")
    assert r.pumps[0].scene.map_mode == "none"


def test_color_style_is_accepted_and_draws_phosphor(rig_factory):  # noqa: F811
    r = rig_factory(cfg({"map": "vector", "map_style": "color"}))
    r.go("radar")
    assert r.pumps[0].scene.map_style == "phosphor"


def test_the_receiver_position_is_in_no_fact_and_registry_is_memory_only():
    from ttywall.plugins.adsb import AdsbPlugin
    assert _adsb.home_of("nobody") is None
    _adsb.remember_home("a", (1.0, 2.0))
    assert _adsb.home_of("a") == (1.0, 2.0)
    _adsb.remember_home("a", None)
    assert _adsb.home_of("a") is None
    assert "home" not in AdsbPlugin.config_schema["properties"]


def test_backups_never_contain_the_tile_cache(tmp_path):
    from tests.settings.test_backup import make, populate
    st, _key, _tls = populate(tmp_path)
    cache = tmp_path / "cache" / "tiles" / "tile.example.net" / "5" / "1"
    cache.mkdir(parents=True)
    (cache / "2.img").write_bytes(b"png")
    for kw in ({}, {"passphrase": "correct horse battery"}):
        data = make(st, tmp_path, **kw)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
        assert not any("cache" in n or "tiles" in n or n.endswith(".img") for n in names)
    st.close()
    assert backup.collect_key_files(tmp_path, None) is not None


def test_schema_accepts_sweep_and_list_size():
    cfg({"sweep": False, "list_size": "normal"})
    cfg({"sweep": True, "list_size": "small"})
    for bad in ({"sweep": "off"}, {"list_size": "huge"}):
        with pytest.raises(ConfigError):
            cfg(bad)


def test_sweep_and_list_size_reach_the_scene(rig_factory):  # noqa: F811
    r = rig_factory(cfg({"sweep": False, "list_size": "normal"}))
    r.go("radar")
    sc = r.pumps[0].scene
    assert (sc.sweep_opt, sc.list_small) == (False, False)
    r2 = rig_factory(cfg({}))
    r2.go("radar")
    assert (r2.pumps[0].scene.sweep_opt, r2.pumps[0].scene.list_small) == (True, True)


def test_scope_option_is_checked_and_reaches_the_scene(rig_factory):  # noqa: F811
    for bad in ({"scope": "oval"}, {"scope": 1}):
        with pytest.raises(ConfigError):
            cfg(bad)
    r = rig_factory(cfg({"scope": "round"}))
    r.go("radar")
    assert r.pumps[0].scene.scope == "round" and not r.pumps[0].scene.square
    r2 = rig_factory(cfg({}))
    r2.go("radar")
    assert r2.pumps[0].scene.scope == "square"
    cfg({"scope": "square"})


def test_a_panned_view_asks_for_other_tiles_and_a_vector_map_follows(tmp_path):
    from ttywall.render.gfx.radar import RadarScene

    sc = RadarScene(640, 400, fmt=None, map="vector", map_airports=False)
    sc.update({"units": "metric", "tracks": [], "names": "", "range_auto_km": 100.0}, 1_800_000_000.0)
    sc.set_home(EGLL)
    a = sc.render(1_800_000_001.0).tobytes()
    sc.set_view(None, 60.0, 0.0, None)
    assert sc.render(1_800_000_001.0).tobytes() != a
    assert sc._map_img[0][-2:] == (60.0, 0.0)
