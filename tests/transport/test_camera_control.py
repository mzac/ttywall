"""Camera pages: picking a camera on the screen (highlight, full screen), the camera command (controller, API-level
refusals, MQTT) and the per-camera settings. Synthetic pictures only."""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import gradient  # noqa: E402
from tests.transport.test_camera_pages import CamRig, FakeHub  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.control.controller import StoreController  # noqa: E402
from ttywall.core import camctl  # noqa: E402
from ttywall.core.camentry import parse_entry  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.render.gfx import camview  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene  # noqa: E402

CAMS = ["cams/Gate", "cams/Rack", {"camera": "cams/Porch", "label": "Porch", "interval": 5, "rotate": 90,
                                   "crop": [0, 0, 50, 50], "fit": "fill"}, "cams/Yard"]
NOW = 1_800_000_000.0


def cfg(cams=None, mode="graphics", g=None):
    return build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": ["Gate = http://cam1.example.net/s.jpg"]}],
        "pages": {"text": {"boxes": []},
                  "cams": {"boxes": [], "graphics": {"scene": "cameras", "cameras": cams or CAMS, "layout": "2x2",
                                                     "interval": 2, **(g or {})}},
                  "cams2": {"boxes": [], "graphics": {"scene": "cameras", "cameras": ["cams/Gate"]}}},
        "displays": {"d1": {"pages": ["text", "cams", "cams2"], "mode": mode, "keyboard": {"mode": "operate", "idle": 20}}},
    })


class KRig(CamRig):
    def __init__(self, clock, config, **kw):
        super().__init__(clock, config, **kw)
        self.v.caps = ("keys",)
        self.ctl = StoreController(self.store, self.reg)
        self.reg.controller = self.ctl

    def key(self, *names):
        for n in names:
            self.reg.keyboard.on_key(self.v, n)
            self.clock.advance(0.05)
        self.clock.advance(0.2)
        self.reg.render_pass()

    @property
    def scene(self):
        return self.v.gfx_pump.scene


@pytest.fixture
def rig(clock):
    def make(config=None, **kw):
        r = KRig(clock, config or cfg(), **kw)
        r.store.register_source("cams", 60.0)
        r.store.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Front gate", "camera/Rack/name": "Server rack",
                                                          "camera/Porch/name": "Porch cam", "camera/Yard/name": "Yard",
                                                          "camera/Spare/name": "Spare"}))
        r.reg.add(r.v)
        r.go("cams")
        return r
    return make


def wanted_cams(r):
    return {(s, c) for s, c, _i in r.hub.wanted}


# ---- picking on the screen ------------------------------------------------------------------------------------------

def test_up_down_highlight_in_reading_order_and_enter_shows_full_screen(rig):
    r = rig()
    sc = r.scene
    assert (sc.sel, sc.full) == (None, False)
    r.key("down")                                   # the first press highlights tile 1, whichever key it is
    assert (sc.sel, sc.full) == (0, False) and r.v.page == "cams"
    r.key("down", "down")
    assert sc.sel == 2
    r.key("up")
    assert sc.sel == 1
    r.key("down", "down", "down", "down")
    assert sc.sel == 3                              # clamped at the last tile
    r.key("enter")
    sc.render(NOW)
    assert (sc.sel, sc.full) == (3, True)
    assert len(sc._shown) == 1 and sc.rects[0][2] > 200   # the whole picture area
    r.key("enter")                                  # Enter again: back to the grid
    assert (sc.sel, sc.full) == (3, False)
    r.key("esc")                                    # Esc: clears the highlight
    assert sc.sel is None
    r.key("enter")
    assert not sc.full and "Up/Down picks a camera" in r.v.keys.message


def test_esc_steps_back_and_up_down_step_through_cameras_in_full_screen(rig):
    r = rig()
    sc = r.scene
    r.key("down", "enter")
    assert sc.full and sc.sel == 0
    r.key("down", "down")
    assert sc.sel == 2
    r.key("up", "up", "up")
    assert sc.sel == 3                              # wraps round
    r.key("esc")
    assert (sc.sel, sc.full) == (3, False)
    r.key("esc")
    assert sc.sel is None
    assert r.v.page == "cams"                       # Esc never changes page


def test_left_right_still_change_the_page_and_clear_the_view(rig):
    r = rig()
    r.key("down", "enter")
    r.key("right")
    assert r.v.page == "cams2"
    r.key("left")
    assert r.v.page == "cams"
    assert r.reg.keyboard.cam_view(r.v, r.clock()).is_default()


def test_view_is_gone_after_the_idle_time(rig):
    r = rig()
    r.key("down", "enter")
    assert r.scene.full
    r.clock.advance(25)
    r.reg.render_pass()
    assert not r.scene.full and r.scene.sel is None


def test_full_screen_holds_the_page_against_rotation(rig):
    r = rig()
    r.reg._rotate_interval = lambda *a, **k: 10.0    # the test display has no rotation of its own
    r.v.rotating, r.v.next_rotate = True, r.clock() + 1
    r.key("down", "enter")
    r.v.pause_until = 0.0
    r.clock.advance(15)
    r.reg.render_pass()
    assert r.v.page == "cams"
    r.key("esc")                                     # back to the grid: the page moves on after the keyboard's hold
    r.clock.advance(r.v.keys.cfg.hold + 25)
    r.reg.render_pass()
    assert r.v.page != "cams"


def test_only_the_cameras_on_screen_are_fetched(rig):
    r = rig()
    r.hub.wanted.clear()
    r.key("down", "down", "down", "enter")          # camera 2 (Porch, its own interval 5) full screen
    r.hub.wanted.clear()
    r.clock.advance(1)
    r.reg.render_pass()
    assert wanted_cams(r) == {("cams", "Porch")}
    assert ("cams", "Porch", 5.0) in r.hub.wanted   # the camera's own interval
    r.key("up", "esc", "esc")
    r.hub.wanted.clear()
    r.clock.advance(1)
    r.reg.render_pass()
    assert wanted_cams(r) == {("cams", c) for c in ("Gate", "Rack", "Porch", "Yard")}
    assert ("cams", "Gate", 2.0) in r.hub.wanted    # the page's interval in the grid


def test_full_screen_uses_one_second_without_an_own_interval(rig):
    r = rig()
    r.key("down", "enter")
    r.hub.wanted.clear()
    r.clock.advance(1)
    r.reg.render_pass()
    assert r.hub.wanted == [("cams", "Gate", 1.0)]


def test_hints_and_help_list_the_keys(rig):
    r = rig()
    r.key("down")
    hints = r.reg.keyboard.footer(r.v, r.clock(), graphics=True)[0]
    text = "  ".join(f"{k} {lab}" for k, lab, *_ in hints)
    assert text.startswith("^v camera  F2-F11 camera n  Enter full screen  Esc back  < > page  Space pause") and text.endswith("? help")
    r.key("enter")
    hints = r.reg.keyboard.footer(r.v, r.clock(), graphics=True)
    assert ("Enter", "shrink", 2) in hints[0] and hints[2] == "FULL SCREEN"
    r.key("?")
    rows = r.scene._help
    keys = " ".join(k for k, _ in rows)
    assert "Up Down" in keys and "Enter" in keys and "Esc" in keys


def test_narrow_picture_drops_the_least_useful_hint_first():
    from ttywall.core import keyboard as K
    hints = K.picture_hints(K.OPERATE)
    ranked = sorted(hints, key=lambda h: -h[2])
    assert ranked[0][0] == "F2-F11" and ranked[1][0] == "1-9"        # dropped first
    assert min(hints, key=lambda h: h[2])[1] == "help"               # help stays
    assert dict((k, r) for k, _l, r in hints)["^v"] < dict((k, r) for k, _l, r in hints)["Esc"]


def test_custom_and_page_keys_keep_working_on_a_camera_page(rig):
    r = rig()
    r.key("3")
    assert r.v.page == "cams2"                      # digits are page jumps
    r.key("d")                                      # nothing bound: ignored
    assert r.v.page == "cams2"


# ---- the scene ---------------------------------------------------------------------------------------------------

def _states(n):
    return [CameraState(frame=CameraFrame(gradient(160, 90, i * 40), NOW, (160, 90), 1)) for i in range(n)]


def test_scene_highlight_and_full_layout_pixels():
    sc = CameraScene(640, 400, cameras=[("c", str(i), f"Cam {i}") for i in range(4)], layout="2x2", title="t")
    sc.feed(_states(4))
    plain = sc.render(NOW).copy()
    sc.set_view(1, False)
    hi = sc.render(NOW)
    x, y, w, h = sc.rects[1]
    assert hi.getpixel((x + 1, y + h // 2)) == (255, 176, 0)         # amber frame on the picked tile
    assert hi.getpixel((x + 4, y + h // 2)) == (0, 0, 0)             # dark line inside it
    ox, oy, ow, oh = sc.rects[0]
    assert hi.getpixel((ox + 1, oy + oh // 2)) == plain.getpixel((ox + 1, oy + oh // 2))   # others untouched
    sc.set_view(1, True)
    full = sc.render(NOW)
    assert sc.rects == [(4, 28, 632, 368)] and full.getpixel((10, 40)) != (255, 176, 0)
    sc.set_view(None, False)
    back = sc.render(NOW)
    assert list(back.getdata()) == list(plain.getdata())              # the grid comes back unchanged


def test_scene_png_for_looking(tmp_path):
    import os
    d = os.environ.get("TTYWALL_CAM_PNG")
    sc = CameraScene(640, 400, cameras=[("c", str(i), f"Cam {i}") for i in range(4)], layout="2x2", title="t",
                     tile_opts=[(None, 0, None, None, None)] * 3 + [("fill", 90, (0, 0, 60, 60), None, None)])
    sc.feed(_states(4))
    sc.set_view(2, False)
    a = sc.render(NOW).copy()
    sc.set_view(3, True)
    b = sc.render(NOW)
    assert a.size == b.size == (640, 400)
    if d:
        a.save(os.path.join(d, "cam_grid_highlight.png"))
        b.save(os.path.join(d, "cam_full.png"))


def test_scene_hidden_tiles_are_not_read_in_full_screen():
    sc = CameraScene(320, 200, cameras=[("c", "a", "A"), ("c", "b", "B")], layout="auto")

    class Boom:
        @property
        def frame(self):
            raise AssertionError("a hidden tile was read")
    sc.feed([Boom(), _states(1)[0]])
    sc.set_view(1, True)
    sc.render(NOW)


# ---- per-camera settings ---------------------------------------------------------------------------------------

def test_entry_parsing_and_messages():
    e = parse_entry("cams/Gate")
    assert (e.source, e.camera, e.label, e.rotate, e.crop) == ("cams", "Gate", "", 0, None)
    e = parse_entry({"camera": "cams/a.b", "label": "L", "interval": 0.5, "fit": "fill", "rotate": 270,
                     "crop": [10, 20, 30, 40], "sharpen": True, "caption": False})
    assert (e.source, e.camera, e.interval, e.rotate, e.crop, e.sharpen, e.caption) == (
        "cams", "a.b", 0.5, 270, (10.0, 20.0, 30.0, 40.0), True, False)
    assert parse_entry({"source": "s", "camera": "c"}).source == "s"
    for bad, msg in (({"camera": "cams/a", "interval": 0.1}, "interval"), ({"camera": "cams/a", "interval": 61}, "interval"),
                     ({"camera": "cams/a", "rotate": 45}, "rotate"), ({"camera": "cams/a", "crop": [0, 0, 101, 5]}, "crop"),
                     ({"camera": "cams/a", "crop": [1, 2, 3]}, "crop"), ({"camera": "cams/a", "fit": "zoom"}, "fit"),
                     ({"camera": "cams/a", "sharpen": 1}, "sharpen"), ({"camera": "cams/a", "wat": 1}, "unknown option"),
                     ({"camera": "nosource"}, "<source>/<camera>"), (5, "mapping")):
        with pytest.raises(ValueError, match=msg):
            parse_entry(bad, "cams.0")


def test_config_rejects_bad_camera_settings_with_the_page_path():
    with pytest.raises(ConfigError, match=r"pages\.cams\.graphics\.cameras\.1\.rotate"):
        cfg(["cams/a", {"camera": "cams/b", "rotate": 45}])
    with pytest.raises(ConfigError):
        cfg(["cams/a", {"camera": "cams/b", "crop": [0, 0, 0, 0]}])


def test_rotate_before_crop_before_fit():
    img = Image.new("RGB", (100, 50), (0, 0, 0))
    img.paste((255, 0, 0), (0, 0, 50, 25))                      # red top-left quarter
    r = camview.prepare(img, 90)
    assert r.size == (50, 100) and r.getpixel((49, 0)) == (255, 0, 0)     # clockwise: top-left goes to top-right
    c = camview.prepare(img, 90, (50, 0, 50, 50))                # right half of the TURNED picture
    assert c.size == (25, 50) and c.getpixel((0, 0)) == (255, 0, 0)
    assert camview.prepare(img) is img
    img180 = camview.prepare(img, 180)
    assert img180.getpixel((99, 49)) == (255, 0, 0)


def test_tile_key_includes_the_settings():
    st = CameraState(frame=CameraFrame(Image.new("RGB", (10, 10)), NOW, (10, 10), 1))
    k = lambda **kw: camview.tile_key(st, "x", 50, 50, now=NOW, **kw)  # noqa: E731
    assert len({k(), k(rotate=90), k(crop=(0, 0, 50, 50)), k(fit="fill")}) == 4


def test_page_entries_reach_the_scene_with_their_settings(rig):
    r = rig()
    sc = r.scene
    assert [c[2] for c in sc.cameras] == ["Front gate", "Server rack", "Porch", "Yard"]    # fact, fact, label, fact
    assert sc.tile_opts[2] == ("fill", 90, (0.0, 0.0, 50.0, 50.0), None, None)
    assert sc.tile_opts[0] == (None, 0, None, None, None)


def test_a_rotated_tile_is_drawn_rotated():
    img = Image.new("RGB", (160, 90), (0, 0, 0))
    img.paste((255, 0, 0), (0, 0, 80, 45))
    st = CameraState(frame=CameraFrame(img, NOW, (160, 90), 1))
    plain = CameraScene(200, 200, cameras=[("c", "a", "A")], layout="1", captions=False)
    rot = CameraScene(200, 200, cameras=[("c", "a", "A")], layout="1", captions=False,
                      tile_opts=[(None, 90, None, None, None)])
    for s in (plain, rot):
        s.feed([st])
    p, q = plain.render(NOW), rot.render(NOW)
    x, y, w, h = plain.rects[0]
    assert p.getpixel((x + 5, y + h // 2 - 40)) == (255, 0, 0) and q.getpixel((x + 5, y + h // 2 - 40)) != (255, 0, 0)


# ---- the camera command ---------------------------------------------------------------------------------------------

def test_choices_none_first_then_every_camera_alphabetically(rig):
    r = rig()
    names = camctl.options(r.reg.config, r.store, "d1")
    assert names[0] == "none"
    assert set(names[1:]) >= {"Front gate", "Server rack", "Porch", "Yard", "Spare"}
    assert names[1:] == sorted(names[1:], key=str.lower)
    assert camctl.resolve(r.reg.config, r.store, "d1", "front GATE").camera == "Gate"
    assert camctl.resolve(r.reg.config, r.store, "d1", "cams/Spare").name == "Spare"
    assert camctl.resolve(r.reg.config, r.store, "d1", "Spare").source == "cams"
    for bad, code in (("Nope", "unknown_camera"), ("", "invalid"), (7, "invalid")):
        with pytest.raises(camctl.CameraRefused) as e:
            camctl.resolve(r.reg.config, r.store, "d1", bad)
        assert e.value.code == code


def test_same_name_twice_gets_the_source_added():
    from types import SimpleNamespace as NS

    class Store:
        def source_ids(self): return ["a", "b"]
        def view(self, s): return NS(facts={"camera/1/name": "Door"})
        def display_state(self, d): return {}
    conf = NS(page_names_for=lambda d, dashboard=None: [], pages={})
    assert [c.name for c in camctl.choices(conf, Store(), "d")] == ["Door (a)", "Door (b)"]
    assert camctl.resolve(conf, Store(), "d", "b/1").source == "b"
    with pytest.raises(camctl.CameraRefused) as e:
        camctl.resolve(conf, Store(), "d", "1")
    assert e.value.code == "ambiguous_camera"


def test_camera_named_none_does_not_clash_with_the_clear_option():
    from types import SimpleNamespace as NS

    class Store:
        def source_ids(self): return ["cams"]
        def view(self, s): return NS(facts={"camera/1/name": "None", "camera/2/name": "Door"})
        def display_state(self, d): return {}
    conf = NS(page_names_for=lambda d, dashboard=None: [], pages={})
    opts = camctl.options(conf, Store(), "d")
    assert opts[0] == "none" and "None (cams)" in opts and "none" not in opts[1:] and "None" not in opts
    assert camctl.resolve(conf, Store(), "d", "None (cams)").camera == "1"
    assert camctl.resolve(conf, Store(), "d", "cams/1").camera == "1"


def test_command_shows_a_camera_full_screen_on_any_page_and_expires(rig):
    r = rig()
    r.go("text")                                     # a text page: the command still takes the screen
    assert not r.v.gfx_pump
    assert r.ctl.set_camera("d1", "Spare", 60) == "Spare"
    r.reg.render_pass()
    sc = r.scene
    assert sc.cameras == [("cams", "Spare", "Spare")] and sc.full and r.v.page == "text"
    assert ("cams", "Spare", 1.0) in r.hub.wanted and r.reg.camera_of("d1") == "Spare"
    assert r.v.cam_count == 1
    r.clock.advance(59)
    r.reg.render_pass()
    assert r.reg.camera_of("d1") == "Spare"
    r.clock.advance(2)
    r.reg.render_pass()
    assert r.reg.camera_of("d1") is None and r.v.gfx_pump is None and r.v.page == "text"
    assert ("G off",) in r.log


def test_command_on_a_camera_page_returns_to_that_page(rig):
    r = rig()
    r.ctl.set_camera("d1", "Porch", 30)
    r.reg.render_pass()
    assert r.scene.cameras == [("cams", "Porch", "Porch")]
    r.clock.advance(31)
    r.reg.render_pass()
    assert [c[2] for c in r.scene.cameras] == ["Front gate", "Server rack", "Porch", "Yard"]


def test_latest_command_wins_and_zero_means_until_cleared(rig):
    r = rig()
    r.ctl.set_camera("d1", "Yard", 30)
    r.ctl.set_camera("d1", "Spare", 0)
    assert r.reg.camera_of("d1") == "Spare"
    r.clock.advance(3000)
    r.reg.render_pass()
    assert r.reg.camera_of("d1") == "Spare"          # 0 = no end
    r.ctl.set_page("d1", "cams2")                    # a page command is a later command
    assert r.reg.camera_of("d1") is None
    r.ctl.set_camera("d1", "Yard")                   # the default is two minutes
    assert r.v.cam_override.until == pytest.approx(r.clock() + 120)
    r.ctl.clear_camera("d1")
    assert r.reg.camera_of("d1") is None


def test_esc_on_the_keyboard_ends_a_shown_camera_and_up_down_do_nothing(rig):
    r = rig()
    audit = []
    r.reg.audit = lambda actor, action, target: audit.append((actor, action, target))
    r.ctl.set_camera("d1", "Yard", 60)
    r.reg.render_pass()
    r.key("down", "enter")
    assert r.reg.camera_of("d1") == "Yard" and r.scene.full and r.scene.sel == 0
    r.key("esc")
    assert r.reg.camera_of("d1") is None
    assert ("display d1 keyboard", "camera_clear", "d1") in audit


def test_command_validates_and_refuses(rig):
    r = rig()
    for bad in (-1, 3601, "x", True):
        with pytest.raises(camctl.CameraRefused) as e:
            r.ctl.set_camera("d1", "Yard", bad)
        assert e.value.code == "invalid"
    with pytest.raises(camctl.CameraRefused) as e:
        r.ctl.set_camera("d1", "Nope")
    assert e.value.code == "unknown_camera" and e.value.status == 422
    with pytest.raises(camctl.CameraRefused) as e:
        r.ctl.set_camera("other", "Yard")
    assert e.value.code == "not_connected"


def test_text_display_and_no_truecolour_are_refused_clearly(rig):
    r = rig(cfg(mode="text"))
    with pytest.raises(camctl.CameraRefused) as e:
        r.ctl.set_camera("d1", "Yard")
    assert e.value.code == "not_graphics" and "text" in e.value.message and e.value.status == 409
    caps = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["idx8z"]}
    r = rig(gfx_caps=caps)
    with pytest.raises(camctl.CameraRefused) as e:
        r.ctl.set_camera("d1", "Yard")
    assert e.value.code == "no_truecolour"


# ---- API ------------------------------------------------------------------------------------------------------------

def test_api_command_maps_refusals_to_errors(rig):
    from ttywall.web.api_displays import _run_command
    from ttywall.web.auth import ApiError

    r = rig()
    row = type("Row", (), {"id": "d1"})()
    ctx = object()
    _run_command(ctx, r.ctl, row, "camera", {"command": "camera", "camera": "Yard", "seconds": 45})
    assert r.reg.camera_of("d1") == "Yard"
    _run_command(ctx, r.ctl, row, "camera_clear", {})
    assert r.reg.camera_of("d1") is None
    for body, status, code in (({"camera": "Nope"}, 422, "unknown_camera"), ({"camera": "Yard", "seconds": 9999}, 422, "invalid"),
                               ({"camera": 5}, 400, "bad_request"), ({"seconds": 5}, 400, "bad_request"),
                               ({"camera": "Yard", "seconds": True}, 400, "bad_request")):
        with pytest.raises(ApiError) as e:
            _run_command(ctx, r.ctl, row, "camera", {"command": "camera", **body})
        assert (e.value.status, e.value.code) == (status, code), body
    r2 = rig(cfg(mode="text"))
    with pytest.raises(ApiError) as e:
        _run_command(ctx, r2.ctl, row, "camera", {"command": "camera", "camera": "Yard"})
    assert (e.value.status, e.value.code) == (409, "not_graphics")


# ---- MQTT -----------------------------------------------------------------------------------------------------------

def test_mqtt_select_discovery_state_and_command(rig):
    from ttywall.control.mqtt import camera_options, discovery_messages, parse_command, state_messages

    r = rig()
    conf = r.reg.config
    opts = camera_options(conf, r.store)
    msgs = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(conf, cameras=opts)}
    sel = next(m for u, m in msgs.items() if u.endswith("_d1_camera"))
    assert sel["options"][0] == "none" and "Front gate" in sel["options"] and sel["state_topic"].endswith("/camera/state")
    assert sel["command_topic"].endswith("d1/camera/set")
    plain = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(conf)}
    assert plain[next(u for u in plain if u.endswith("_d1_camera"))]["options"] == ["none"]
    topic = sel["command_topic"]
    c = parse_command(conf, topic, "Front gate")
    assert (c.name, c.display, c.value) == ("camera", "d1", ("Front gate", None))
    c = parse_command(conf, topic, '{"camera": "Front gate", "seconds": 60}')
    assert c.value == ("Front gate", 60)
    assert parse_command(conf, topic, "") is None and parse_command(conf, topic, '{"seconds": 1}') is None
    assert parse_command(conf, topic, '{"camera": "x", "seconds": true}') is None

    def state():
        return {t: p for t, p, _ in state_messages(conf, r.store, r.reg, 5)}
    assert state()[sel["state_topic"]] == "none"

    class Bridge:                                    # only handle_message and its dispatch are needed
        pass
    from ttywall.control.mqtt import MqttBridge
    b = MqttBridge.__new__(MqttBridge)
    b.config, b.controller, b.mute_minutes = conf, r.ctl, 30
    from ttywall.control.mqtt import Names
    b.names = Names.of(conf)
    assert b.handle_message(topic, '{"camera": "Yard", "seconds": 60}') is True
    assert r.reg.camera_of("d1") == "Yard" and state()[sel["state_topic"]] == "Yard"
    assert r.v.cam_override.until == pytest.approx(r.clock() + 60)
    assert b.handle_message(topic, "none") is True and r.reg.camera_of("d1") is None
    assert b.handle_message(topic, "Nope") is False      # refused: logged, nothing shown
    r2 = rig(cfg(mode="text"))
    b.controller = r2.ctl
    assert b.handle_message(topic, "Yard") is False


def test_a_shown_camera_that_cannot_be_shown_does_not_stop_the_rotation(rig):
    r = rig()
    r.reg._rotate_interval = lambda *a, **k: 10.0
    r.ctl.set_camera("d1", "Spare", 0)               # until cleared
    r.reg.render_pass()
    r.v.rotating, r.v.next_rotate, r.v.pause_until = True, r.clock() + 1, 0.0
    r.clock.advance(100)
    r.reg.render_pass()
    assert r.v.page == "cams" and r.reg.camera_of("d1") == "Spare"     # shown: the page holds
    r.ctl.set_mode("d1", "text")                     # the display goes to text: no picture can show the camera
    r.reg.render_pass()
    assert r.v.gfx_pump is None
    r.reg._rotate_interval = lambda *a, **k: 10.0
    r.v.rotating, r.v.next_rotate, r.v.pause_until = True, r.clock() + 1, 0.0
    r.clock.advance(30)
    r.reg.render_pass()
    assert r.v.page != "cams"


def test_highlight_on_a_one_camera_page_and_the_caption_stays_readable():
    sc = CameraScene(640, 400, cameras=[("c", "0", "Cam 0")], layout="auto", title="t")
    sc.feed(_states(1))
    plain = sc.render(NOW).copy()
    sc.set_view(0, False)
    hi = sc.render(NOW)
    x, y, w, h = sc.rects[0]
    assert hi.getpixel((x + 1, y + h // 2)) == (255, 176, 0)       # the frame shows with one tile too
    # the caption bar is drawn again inside the frame: its bottom rows are not covered by the frame
    cap = [hi.getpixel((x + w // 2, y + h - 1 - HL)) for HL in range(6, 12)]
    assert all(p != (255, 176, 0) for p in cap) and list(plain.getdata()) != list(hi.getdata())


def test_choices_follow_the_dashboard_override_and_scan_each_source_once(clock, monkeypatch):
    from ttywall.core.state import Store
    config = build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": ["Gate = http://cam1.example.net/s.jpg"]}],
        "pages": {"a": {"boxes": []},
                  "b": {"boxes": [], "graphics": {"scene": "cameras", "cameras": [
                      {"camera": "cams/Gate", "label": "Front"}, "cams/Yard"]}}},
        "dashboards": {"da": {"pages": ["a"]}, "db": {"pages": ["b"]}},
        "displays": {"d1": {"dashboard": "da"}},
    })
    store = Store(clock=clock)
    store.register_source("cams", 60.0)
    store.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Gate", "camera/Yard/name": "Yard"}))
    assert [c.name for c in camctl.choices(config, store, "d1")] == ["Gate", "Yard"]
    store.set_display_state("d1", dashboard="db")
    assert [c.name for c in camctl.choices(config, store, "d1")] == ["Front", "Yard"]
    calls = []
    real = camctl._source_cameras
    monkeypatch.setattr(camctl, "_source_cameras", lambda st, s: calls.append(s) or real(st, s))
    camctl.choices(config, store, "d1")
    assert calls == ["cams"]


def test_camera_note_for_the_mirror_names_the_camera_and_time_left(rig):
    r = rig()
    assert r.reg.camera_note("d1") is None
    r.ctl.set_camera("d1", "Yard", 60)
    note = r.reg.camera_note("d1")
    assert (note["name"], note["seconds_left"]) == ("Yard", 60)
    assert re.fullmatch(r"\d\d:\d\d", note["until"])
    r.clock.advance(20)
    assert r.reg.camera_note("d1")["seconds_left"] == 40
    r.clock.advance(40)  # ran out, before the next render pass clears it: no note
    assert r.reg.camera_note("d1") is None
    r.ctl.set_camera("d1", "Yard", 0)
    assert r.reg.camera_note("d1") == {"name": "Yard", "seconds_left": None, "until": None}
    r.ctl.clear_camera("d1")
    assert r.reg.camera_note("d1") is None


def test_moving_the_highlight_repaints_the_tile_that_was_skipped_under_it():
    kw = dict(cameras=[("c", str(i), f"Cam {i}") for i in range(4)], layout="2x2", title="t")
    a = CameraScene(640, 400, **kw)
    a.feed(_states(4))
    a.set_view(0, False)
    a.render(NOW)
    a.set_view(1, False)
    a.render(NOW)
    a.set_view(None, False)
    moved = a.render(NOW)
    b = CameraScene(640, 400, **kw)
    b.feed(_states(4))
    assert list(moved.getdata()) == list(b.render(NOW).getdata())


# ---- default F-keys (#282) ---------------------------------------------------------------------------------------

def test_f_keys_pick_cameras_and_f12_identifies(rig):
    r = rig()
    sc = r.scene
    assert {"f2", "f12"} <= set(r.reg.keyboard._names(r.v, r.reg.keyboard.config_for("d1")))
    r.key("f3")
    assert (sc.sel, sc.full) == (1, False)
    r.key("f3")
    assert sc.full
    r.key("f2")
    assert sc.sel == 0
    seen = []
    r.ctl.identify = lambda did, **kw: seen.append(did)
    r.key("f12")
    assert seen == ["d1"]


def test_a_custom_f_key_wins_over_the_default():
    from ttywall.core import keyboard as K
    assert K.fkey_action("f12") == "identify" and K.fkey_action("f2") is None
    assert K.fkey_action("f2", cam="grid") == "cam_pick_1" and K.fkey_action("f11", cam="sel") == "cam_pick_9"
    assert K.fkey_action("f2", cam="override") is None
    assert K.key_error("f12") is None and K.key_error("f2") is None  # still bindable


def test_f_key_beyond_the_grid_shows_full_screen_and_a_missing_camera_says_so(rig):
    r = rig(cfg(cams=[*CAMS, "cams/Spare"]))  # five cameras, a 2x2 grid shows four
    sc = r.scene
    r.key("f7")  # camera 5 (F5 is repaint): not in the grid
    assert (sc.sel, sc.full) == (4, True)
    r.key("f8")  # camera 6: the page has five
    assert "no camera 6 here" in r.reg.keyboard.footer(r.v, r.clock(), graphics=True)[1:]
    assert (sc.sel, sc.full) == (4, True)


def test_custom_keys_are_never_cut_by_the_default_f_keys():
    import string
    from ttywall.core import keyboard as K
    custom = [c for c in string.ascii_letters if K.key_error(c) is None][:32]
    sent = K.keys_for(K.OPERATE, chooser=True, custom=custom)
    assert len(sent) == K.MAX_SEND and set(custom) <= set(sent)
    assert set(K.FKEY_DEFAULTS) <= set(K.keys_for(K.OPERATE, chooser=True))


# ---- #283: video pages -----------------------------------------------------------------------------------------------

def test_video_page_reaches_the_hub_and_keeps_its_label_everywhere(rig):
    from ttywall.render.layout import render_page
    from ttywall.render.term import XTERM
    from ttywall.render.widgets import HeaderInfo

    conf = cfg(cams=[{"camera": "cams/Gate", "label": "Gate live", "interval": 0.1}], g={"video": True, "layout": "auto",
                                                                                          "interval": 0.2})
    r = rig(conf)
    assert ("cams", "Gate", 0.1) in r.hub.wanted                     # the entry's interval, not clamped to 0.5
    assert "Gate live" in camctl.options(r.reg.config, r.store, "d1")  # the select keeps the page's label
    r.store.pages = conf.pages
    info = HeaderInfo(display_id="d1", page_name="cams", page_index=0, page_count=2, now=NOW, timezone="UTC",
                      connected_since=None, screen_on=True)
    text = "\n".join(render_page(r.store, "cams", 60, 12, XTERM, 0, info).text_lines())
    assert "[camera Gate live]" in text                               # the text version lists it too


def test_video_page_interval_without_an_own_one(rig):
    r = rig(cfg(cams=["cams/Gate"], g={"video": True, "layout": "auto", "interval": 0.2}))
    assert ("cams", "Gate", 0.2) in r.hub.wanted
    with pytest.raises(ConfigError, match="video"):
        cfg(cams=["cams/Gate"], g={"interval": 0.2})
