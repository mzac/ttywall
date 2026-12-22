"""The night look and brightness on a display (#799): the text palette, the mirror, graphics pumps, and every way to
switch them (setting, schedule, MQTT, key). Synthetic data only."""
from __future__ import annotations

import re

import pytest

from tests.transport.test_keys import Rig, cfg
from ttywall.config import ConfigError, build_config
from ttywall.control import mqtt
from ttywall.core import dashboards as dash
from ttywall.core import keyboard as K
from ttywall.core.schedules import ScheduleEngine
from ttywall.core.state import Store
from ttywall.render import night
from ttywall.render import themes as T
from ttywall.render.term import LINUX

OFF = night.PLAIN


def palettes(data: bytes) -> list[str]:
    """The colours of every ``OSC 4`` in what was sent (the xterm form of the palette)."""
    return re.findall(r"\x1b\]4;\d+;#?(?:rgb:)?([0-9a-fA-F/]+)", data.decode("utf-8", "replace"))


def only_red(colours) -> bool:
    return all(c.lstrip("#")[2:] == "0000" for c in colours)


def test_the_red_theme_is_pure_red_and_listed():
    assert "red" in T.BUILTIN and "red" in cfg().theme_names()
    assert only_red(T.BUILTIN["red"].palette) and T.BUILTIN["red"].palette[0] == "000000"
    assert int(T.BUILTIN["red"].palette[8][:2], 16) >= 160                    # dim labels are lifted


@pytest.mark.parametrize("name", list(T.BUILTIN))
def test_night_and_brightness_of_any_theme(name):
    base = T.BUILTIN[name]
    assert T.for_look(base, OFF) is base
    red = T.for_look(base, night.Look("red", 100))
    assert only_red(red.palette) and red.palette == T.BUILTIN["red"].palette and red.lines == base.lines
    assert red.key != base.key or name == "red"
    half = T.for_look(base, night.Look("off", 50))
    assert [int(c[:2], 16) for c in half.palette] == [round(int(c[:2], 16) * 0.5) for c in base.palette]
    assert only_red(T.for_look(base, night.Look("red", 10)).palette)
    assert only_red(T.apply_profile(LINUX, red).palette)


def test_config_takes_and_checks_the_settings():
    c = cfg(displays={"d1": {"night": "red", "brightness": 40}})
    assert (c.displays["d1"].night, c.displays["d1"].brightness) == ("red", 40)
    d = cfg().displays["d1"]
    assert (d.night, d.brightness) == ("off", 100)
    for bad in ({"night": "blue"}, {"brightness": 5}, {"brightness": 101}):
        with pytest.raises(ConfigError):
            cfg(displays={"d1": bad})


def test_a_command_repaints_once_and_the_mirror_grid_takes_the_red_palette(clock):
    r = Rig(clock)
    r.out.clear()
    r.ctl.set_night("d1", "red")
    r.pass_()
    sent = b"".join(r.out)
    colours = [c.replace("/", "") for c in palettes(sent)]
    assert colours and all(c.lower()[-4:] == "0000" or c.lower()[2:4] == "00" for c in colours)
    assert only_red(r.reg.theme_for("d1").palette) and r.v.theme_key == r.reg.theme_for("d1").key
    assert r.reg.base_theme_for("d1").id == "dark16"
    r.out.clear()
    r.ctl.set_night("d1", None)
    r.ctl.set_brightness("d1", 30)
    r.pass_()
    assert r.reg.theme_for("d1").palette != T.DEFAULT.palette and palettes(b"".join(r.out))
    r.ctl.set_brightness("d1", None)
    r.pass_()
    assert r.reg.theme_for("d1") is T.DEFAULT or r.reg.theme_for("d1").palette == T.DEFAULT.palette


def test_key_shift_n_switches_and_is_audited(clock):
    r = Rig(clock, kb={"mode": "navigate"})
    assert K.NIGHT_KEY in r.sent_keys
    r.key("N")
    assert r.reg.look_for("d1").red and ("key N", "night red") in [(a, t) for _w, a, t in r.audit]
    r.key("N")
    assert not r.reg.look_for("d1").red
    page = r.v.page
    r.key("n")                                             # n is still the next page
    assert r.v.page != page


def test_a_custom_key_on_shift_n_wins(clock):
    r = Rig(clock, kb={"mode": "navigate", "keys": {"N": {"page": "p3"}}})
    r.key("N")
    assert r.v.page == "p3" and not r.reg.look_for("d1").red


def test_schedule_sets_both_and_a_later_command_wins(clock):
    c = cfg(schedules={"dusk": {"start": "20:00", "end": "06:00", "set": {"night": "red", "brightness": 40}}},
            server={"timezone": "UTC"})
    r = Rig(clock)
    eng = ScheduleEngine(r.store, r.ctl, lambda: c, clock)
    day = 1_800_000_000 - (1_800_000_000 % 86400)
    clock.t = day + 20 * 3600 + 60
    assert set(eng.evaluate()) >= {"d1.night", "d1.brightness"}
    assert dash.effective_look(c, r.store.display_state("d1"), "d1") == night.Look("red", 40)
    clock.advance(600)
    r.ctl.set_night("d1", "off")                           # later than the 20:00 boundary: nothing re-asserts it
    eng.evaluate()
    assert dash.effective_look(c, r.store.display_state("d1"), "d1") == night.Look("off", 40)
    clock.t = day + 86400 + 6 * 3600 + 60
    eng.evaluate()
    assert dash.effective_look(c, r.store.display_state("d1"), "d1") == OFF


def test_schedule_accepts_a_bare_yaml_off():
    assert cfg(displays={"d1": {"night": False}}).displays["d1"].night == "off"
    c = cfg(schedules={"day": {"start": "07:00", "end": "19:00", "set": {"night": False}}})
    assert c.schedules[0].set == {"night": "off"}
    with pytest.raises(ConfigError):
        cfg(schedules={"x": {"start": "07:00", "end": "19:00", "set": {"brightness": 5}}})


def test_mqtt_commands():
    c = cfg()
    base = mqtt.Names.of(c).instance + "/display/d1/"
    cmd = mqtt.parse_command(c, base + "night/set", "red")
    assert (cmd.name, cmd.value) == ("night", "red")
    assert mqtt.parse_command(c, base + "brightness/set", "40").value == 40
    for entity, bad in (("night", "blue"), ("brightness", "5"), ("brightness", "nan"), ("brightness", "x")):
        assert mqtt.parse_command(c, base + entity + "/set", bad) is None


def test_runtime_state_survives_a_restart(clock, tmp_path):
    path = str(tmp_path / "state.json")
    store = Store(clock=clock, path=path)
    store.set_display_state("d1", night="red", brightness=55, by="mqtt")
    store.save()
    assert dash.effective_look(cfg(), Store(clock=clock, path=path).display_state("d1"), "d1") == night.Look("red", 55)


def test_pixel_boxes_of_a_light_theme_stay_dark_in_the_red_look(clock):
    r = Rig(clock)
    r.ctl.set_theme("d1", "light16")
    assert r.reg.pixel_theme_for("d1").palette[0] != "000000"
    r.ctl.set_night("d1", "red")
    r.ctl.set_brightness("d1", 30)
    assert r.reg.pixel_theme_for("d1").palette == T.BUILTIN["red"].palette      # the pump applies the brightness
